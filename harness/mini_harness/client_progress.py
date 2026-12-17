"""Terminal rendering for service progress and repository state."""


from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .client_api import ServiceClient


def _describe_worker(status: dict[str, Any]) -> str:
    state = "ativo" if status.get("alive") else "PARADO"
    text = (
        f"worker={state} pid={status.get('pid')} reloads={status.get('reloads')} "
        f"uptime={status.get('service_uptime')}s"
    )

    job = status.get("job")

    if job:
        text += f" | turno em andamento há {job.get('elapsed')}s"

        progress = job.get("progress") or {}
        if progress.get("text"):
            text += f" | {progress['text']}"

    return text

class ProgressPrinter:
    """Mostra o que o agente está FAZENDO, não um cronômetro solto.

    O turno é uma requisição HTTP só, então nada chega ao chat até o fim.
    A cada batida o cliente lê o `/status` (leitura rápida, não espera o
    turno) e imprime o que o worker informou:

      · lendo harness/mini_harness/shell.py
      · leu harness/mini_harness/shell.py (0.1s)
      · escreveu teste.txt (0.0s)

    Quando não há passo novo, repete a **atividade atual** (não "trabalhando
    há Ns"), e só a cada `quiet_interval` segundos — durante uma chamada
    longa ao modelo aparece `· pensando (iteração 4) — 10s`, que é o que
    mostra que o turno está vivo e onde ele está.
    """

    def __init__(
        self,
        client: "ServiceClient",
        session_id: str,
        out: Callable[[str], None],
        *,
        quiet_interval: float = 10.0,
    ) -> None:
        self.client = client
        self.session_id = session_id
        self.out = out
        self.seen = 0  # maior `seq` já impresso
        self.quiet_interval = float(quiet_interval)
        self.last_printed = 0.0  # segundos do turno na última linha impressa
        # Passos idênticos em sequência são agrupados antes de sair na tela
        # ("· executou comando X (4x)") em vez de virar 4 linhas repetidas.
        self._buffer_text = ""
        self._buffer_count = 0

    def _flush(self) -> None:
        if not self._buffer_text:
            return

        sufixo = f" ({self._buffer_count}x)" if self._buffer_count > 1 else ""
        self.out(f"  · {self._buffer_text}{sufixo}")
        self._buffer_text = ""
        self._buffer_count = 0

    def flush(self) -> None:
        """Imprime o que ficou pendente (chamado no fim do turno)."""
        self._flush()

    def _job(self) -> dict[str, Any]:
        # `progress_snapshot` não repete em caso de falha: o heartbeat nunca
        # pode travar o chat esperando o serviço voltar.
        leitor = getattr(self.client, "progress_snapshot", None)

        if callable(leitor):
            return (leitor() or {}).get("job") or {}

        return (self.client.status() or {}).get("job") or {}

    def tick(self, seconds: float) -> None:
        job: dict[str, Any] = {}

        try:
            job = self._job() or {}
        except Exception:  # heartbeat nunca derruba o chat
            job = {}

        if job.get("session") not in (None, self.session_id):
            job = {}

        printed = False

        for step in job.get("steps") or []:
            try:
                seq = int(step.get("seq") or 0)
            except (TypeError, ValueError):
                continue

            if seq <= self.seen:
                continue

            self.seen = seq
            texto = str(step.get("text") or "").strip()

            if not texto:
                continue

            agente = f"{step.get('agent')} · " if step.get("agent") else ""
            linha = f"{agente}{texto}"

            if linha == self._buffer_text:
                self._buffer_count += 1
            else:
                self._flush()
                self._buffer_text = linha
                self._buffer_count = 1

            printed = True

        if printed:
            # Passo novo já mostra que o agente está andando: não repete.
            self.last_printed = seconds
            return

        # Sem passo novo: repete a ATIVIDADE (não um cronômetro solto) e só
        # de tempos em tempos, para não inundar o chat.
        if seconds - self.last_printed < self.quiet_interval:
            return

        self._flush()
        self.last_printed = seconds
        # Repete a ATIVIDADE atual (o que o worker está fazendo), não um
        # cronômetro solto: "· pensando (iteração 3) — 20s" ou, sem passo
        # conhecido, "· aguardando o modelo — 20s".
        atividade = str((job.get("progress") or {}).get("text") or "").strip()
        self.out(f"  · {atividade or 'aguardando o modelo'} — {seconds:.0f}s")

def git_summary(workspace: str | Path | None) -> str:
    """Resumo curto do git do workspace: 'main, limpo' / 'main, 2 alterados'.

    Devolve "" quando não é um repositório git ou o git não está disponível.
    Funciona também em repositório sem commits (usa symbolic-ref).
    """
    if not workspace:
        return ""

    def _git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )

    try:
        dentro = _git("rev-parse", "--is-inside-work-tree")

        if dentro.returncode != 0 or dentro.stdout.strip() != "true":
            return ""

        branch = _git("rev-parse", "--abbrev-ref", "HEAD")
        nome = branch.stdout.strip() if branch.returncode == 0 else ""

        if not nome:
            simbolica = _git("symbolic-ref", "--short", "HEAD")
            nome = simbolica.stdout.strip() if simbolica.returncode == 0 else ""

        status = _git("status", "--porcelain")
    except (OSError, subprocess.SubprocessError):
        return ""

    nome = nome or "?"
    alteracoes = len([l for l in (status.stdout or "").splitlines() if l.strip()])

    if alteracoes:
        return f"{nome}, {alteracoes} alteração(ões) não commitada(s)"

    return f"{nome}, limpo"
