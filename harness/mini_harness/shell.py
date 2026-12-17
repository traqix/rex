"""Execução de comandos PowerShell com política de autorização."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from typing import Callable, Optional

from .workspace import Workspace

# Comandos que nunca são liberados automaticamente: sempre pedem confirmação.
DANGEROUS_PATTERNS: tuple[str, ...] = (
    r"\bRemove-Item\b",
    r"\bRemove-ItemProperty\b",
    r"\bClear-Content\b",
    r"\bFormat-Volume\b",
    r"\bFormat-Partition\b",
    r"\bClear-Disk\b",
    r"\bInitialize-Disk\b",
    r"\bSet-ExecutionPolicy\b",
    r"\bRestart-Computer\b",
    r"\bStop-Computer\b",
    r"\bshutdown\b",
    r"\bdiskpart\b",
    r"\breg(?:\.exe)?\s+(?:delete|add)\b",
    r"\b(?:del|erase|rmdir)\s+",
    r"\brd\s+",
    r"\bgit\s+clean\b",
    r"\bgit\s+reset\s+--hard\b",
    r"\bgit\s+push\b.*(?:--force\b|\s-f\b)",
    r"\bgit\s+branch\s+(?:-\s?D\b|-D\b|--delete\s+--force\b)",
    r"\bgit\s+checkout\s+(?:--\s|\.\s*$)",
    r"\b(?:Invoke-Expression|iex)\b",
    r"\bStart-Process\b",
    r"\b(?:curl|wget)\b.*\|\s*(?:iex|powershell)",
)

MAX_OUTPUT_CHARS = 15_000

# Aprovador: recebe (comando, é_perigoso) e devolve True para executar.
Approver = Callable[[str, bool], bool]

# Mensagem padrão quando a negação é uma decisão do usuário (modo terminal).
DENIED_MESSAGE = "Comando não autorizado pelo usuário."

# Motivos usados quando a negação é de política (serviço/equipe, sem terminal
# para perguntar). São acionáveis: dizem ao modelo e ao usuário o que fazer.
DENIED_AUTO_OFF = (
    "Comando bloqueado: o modo automático está desligado. "
    "Para liberar comandos comuns use /auto on no chat (ou --auto no agente, "
    "ou HARNESS_AUTO_APPROVE=true no .env)."
)
DENIED_DANGEROUS = (
    "Comando bloqueado: classificado como perigoso. "
    "No chat, ligue /auto on e depois /danger on (no agente, --auto e "
    "confirmar o pedido)."
)

# Traduz a negativa numa explicação legível (comando, é_perigoso) -> texto.
DenyMessage = Callable[[str, bool], str]


def is_dangerous(command: str) -> bool:
    """Classifica o comando como perigoso segundo `DANGEROUS_PATTERNS`."""
    return any(
        re.search(pattern, command, re.IGNORECASE)
        for pattern in DANGEROUS_PATTERNS
    )


def _deny_all(command: str, dangerous: bool) -> bool:
    """Política padrão: nada é executado sem um aprovador explícito."""
    return False


def kill_process_tree(process: "subprocess.Popen[str]", grace: float = 5.0) -> None:
    """Mata o processo E os filhos que ele criou.

    No Windows, `process.kill()` derruba só o `powershell.exe`; o que ele
    lançou (`node`, `pytest`, `npm run dev`) continua vivo e SEGURANDO os
    pipes — o `communicate()` seguinte volta a bloquear e o turno pendura.
    `taskkill /T /F` leva a árvore inteira; o `kill()` fica de reserva.
    """
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                capture_output=True,
                timeout=grace,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        process.kill()
    except OSError:
        pass


def _drain(process: "subprocess.Popen[str]", grace: float = 5.0) -> None:
    """Fecha os pipes depois do kill, sem deixar o `communicate` pendurar."""
    try:
        process.communicate(timeout=grace)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass


@dataclass(frozen=True)
class CommandResult:
    """Resultado de uma tentativa de execução."""

    command: str
    authorized: bool
    returncode: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    error: Optional[str] = None
    dangerous: bool = False
    denial: Optional[str] = None

    @property
    def succeeded(self) -> bool:
        return (
            self.authorized
            and self.error is None
            and self.returncode == 0
        )

    def to_text(self) -> str:
        """Representação textual devolvida ao modelo."""
        # O erro concreto vem primeiro: um comando vazio ou um timeout tem
        # motivo próprio e não pode virar "não autorizado".
        if self.error:
            return self.error

        if not self.authorized:
            return self.denial or DENIED_MESSAGE

        stdout = self.stdout[-MAX_OUTPUT_CHARS:]
        stderr = self.stderr[-MAX_OUTPUT_CHARS:]

        return (
            f"EXIT CODE: {self.returncode}\n\n"
            f"STDOUT:\n{stdout}\n\n"
            f"STDERR:\n{stderr}"
        )


class Shell:
    """Roda comandos no workspace, sempre com autorização prévia."""

    def __init__(
        self,
        workspace: Workspace,
        *,
        timeout: int = 120,
        authorize: Optional[Approver] = None,
        deny_message: Optional[DenyMessage] = None,
        executable: str = "powershell.exe",
    ) -> None:
        self.workspace = workspace
        self.timeout = int(timeout)
        self.authorize: Approver = authorize or _deny_all
        self.deny_message = deny_message
        self.executable = executable

    def build_argv(self, command: str) -> list[str]:
        return [
            self.executable,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command,
        ]

    def build_env(self) -> dict[str, str]:
        """Ambiente do subprocesso.

        Desliga prompts interativos (git, paginadores) para o comando nunca
        ficar esperando entrada do usuário até estourar o timeout.
        """
        env = dict(os.environ)
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        env.setdefault("GIT_PAGER", "cat")
        env.setdefault("GIT_EDITOR", "true")
        env.setdefault("PAGER", "cat")
        return env

    def run(self, command: str) -> CommandResult:
        command = (command or "").strip()

        if not command:
            return CommandResult(
                command=command, authorized=False, error="Comando vazio."
            )

        dangerous = is_dangerous(command)

        if not bool(self.authorize(command, dangerous)):
            denial = None

            if self.deny_message is not None:
                try:
                    denial = str(self.deny_message(command, dangerous))
                except Exception:  # explicação nunca derruba a execução
                    denial = None

            return CommandResult(
                command=command,
                authorized=False,
                dangerous=dangerous,
                denial=denial,
            )

        try:
            process = subprocess.Popen(
                self.build_argv(command),
                cwd=str(self.workspace.root),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                env=self.build_env(),
            )
        except OSError as exc:
            return CommandResult(
                command=command,
                authorized=True,
                error=f"Erro ao iniciar o shell: {exc}",
                dangerous=dangerous,
            )

        try:
            stdout, stderr = process.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            # O timeout só é confiável se a ÁRVORE morrer: filhos vivos
            # segurariam os pipes e o communicate() seguinte voltaria a
            # bloquear (o turno ficava pendurado em vez de devolver erro).
            kill_process_tree(process)
            _drain(process)

            return CommandResult(
                command=command,
                authorized=True,
                error=f"Comando excedeu {self.timeout} segundos.",
                dangerous=dangerous,
            )

        return CommandResult(
            command=command,
            authorized=True,
            returncode=process.returncode,
            stdout=stdout or "",
            stderr=stderr or "",
            dangerous=dangerous,
        )
