"""Leitura de mensagem do chat: junta paste multi-linha, cerca e continuação.

Problema que isto resolve: `input()` lê **uma linha por vez**. Num console,
um paste de várias linhas deixa o resto no buffer de entrada — e o chat
acabava tratando cada linha colada como uma mensagem separada (a primeira ia
para o modelo, a segunda podia até ser interpretada como comando).

Regras, em ordem:

1. **Cerca** — linha que é só `\"\"\"`, `'''` ou ```` ``` ```` abre um bloco
   que termina na mesma cerca. Serve para escrever código/mensagens longas de
   forma controlada, sem depender de detecção de console.
2. **Continuação** — linha terminada em `\\` continua na próxima (estilo
   shell). A barra é removida e as linhas são unidas com `\\n`.
3. **Paste** — se o console já tem linhas bufferizadas (`console_has_pending`)
   elas são drenadas e unidas numa **única** mensagem, sem prompt entre elas
   (o texto já está ecoado na tela).
4. **Fora de um console** (stdin redirecionado/pipe, testes, CI): volta ao
   comportamento linha por linha — automação (`echo ... | python client.py`)
   continua determinística.

O leitor é injetável (`read`, `has_pending`) — daí ser testável sem terminal.
"""

from __future__ import annotations

import sys
from typing import Callable, Optional

CONTINUATION_PROMPT = "... > "
FENCES = ('"""', "'''", "```")

# Tetos de segurança: nada de loops infinitos com entrada malformada.
MAX_PASTE_LINES = 2000
MAX_FENCE_LINES = 2000
MAX_CONTINUATION_LINES = 500


def console_has_pending() -> bool:
    """Há mais entrada já disponível no console (sinal típico de paste)?

    Só tenta quando `sys.stdin` é um terminal de verdade — com stdin
    redirecionado (pipe/arquivo) devolve False, preservando a leitura linha
    por linha em automação. Qualquer falha do sistema operacional conta como
    "sem pendência": o pior caso é voltar ao comportamento antigo.
    """
    try:
        stream = sys.stdin

        if stream is None or not stream.isatty():
            return False

        if sys.platform == "win32":
            import msvcrt

            return bool(msvcrt.kbhit())

        import select

        prontos, _, _ = select.select([stream], [], [], 0)
        return bool(prontos)
    except Exception:
        return False


def is_fence(line: str) -> bool:
    """A linha é uma cerca de bloco (`\"\"\"`, `'''` ou ```` ``` ````)?"""
    return line.strip() in FENCES


def _continua(line: str) -> bool:
    """A linha termina em `\\` (continuação para a próxima linha)?"""
    return line.rstrip().endswith("\\")


def _sem_barra(line: str) -> str:
    """Remove a barra final que marca continuação (mantendo o resto)."""
    return line.rstrip()[:-1]


def _detectar(detector: Callable[[], bool]) -> bool:
    try:
        return bool(detector())
    except Exception:
        return False


def read_message(
    prompt: str = "\nVocê > ",
    *,
    read: Callable[[str], str] = input,
    has_pending: Optional[Callable[[], bool]] = None,
    out: Callable[[str], None] = print,
    continuation_prompt: str = CONTINUATION_PROMPT,
    max_fence_lines: int = MAX_FENCE_LINES,
    max_paste_lines: int = MAX_PASTE_LINES,
    max_continuation_lines: int = MAX_CONTINUATION_LINES,
) -> str:
    """Lê uma mensagem completa (pode ter várias linhas).

    Devolve o texto já com `\\n` internos preservados (o chamador decide se
    dá `strip`). Pode levantar `EOFError` (fim da entrada) ou
    `KeyboardInterrupt` (Ctrl+C na primeira linha) — quem chama é que decide
    o que fazer com isso.
    """
    detector = has_pending or console_has_pending

    primeira = read(prompt)

    # 1) bloco cercado por """ / ''' / ```
    if is_fence(primeira):
        cerca = primeira.strip()
        linhas: list[str] = []

        for _ in range(max(1, int(max_fence_lines))):
            linha = read(continuation_prompt)

            if is_fence(linha) and linha.strip() == cerca:
                return "\n".join(linhas)

            linhas.append(linha)

        out(f"[entrada truncada em {max_fence_lines} linhas — cerca não fechada]")
        return "\n".join(linhas)

    # 2) continuação por barra invertida no fim da linha
    if _continua(primeira):
        partes = [_sem_barra(primeira)]

        for _ in range(max(1, int(max_continuation_lines))):
            linha = read(continuation_prompt)

            if not _continua(linha):
                partes.append(linha)
                break

            partes.append(_sem_barra(linha))
        else:
            out(f"[entrada truncada em {max_continuation_lines} linhas]")

        return "\n".join(partes)

    # 3) paste: linhas já bufferizadas no console viram uma mensagem só
    linhas = [primeira]

    while len(linhas) < max(1, int(max_paste_lines)) and _detectar(detector):
        try:
            linhas.append(read(""))
        except (EOFError, KeyboardInterrupt):
            break

    return "\n".join(linhas)


def describe_message(text: str) -> str:
    """Resumo curto de uma mensagem (para confirmar o que foi colado)."""
    linhas = text.count("\n") + 1

    if linhas == 1:
        return ""

    return f"mensagem com {linhas} linhas ({len(text)} caracteres)"
