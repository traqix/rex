"""Como cada ferramenta aparece no andamento do turno (chat e log).

O que vai para a tela é curto: o ALVO da operação e, quando faz sentido, a
faixa de linhas (`agent.py:520-559`). Nunca o conteúdo lido — o objetivo é
ver ONDE o agente está entrando (e perceber um loop de releitura), não o texto
inteiro.

Antes, `read_file(offset=520, limit=40)` aparecia só como
"lendo harness/mini_harness/agent.py": dava para ver o arquivo, não a linha.
"""

from __future__ import annotations

from typing import Any

# Verbos: `TOOL_VERB_NOW` aparece enquanto a ferramenta roda ("lendo X"),
# `TOOL_VERB_DONE` quando termina ("leu X (0.1s)").
TOOL_VERB_NOW: dict[str, str] = {
    "list_files": "listando",
    "read_file": "lendo",
    "read_files": "lendo arquivos",
    "search_text": "buscando",
    "search_symbols": "procurando símbolo",
    "read_symbol": "lendo símbolo",
    "inspect_code": "inspecionando código",
    "project_map": "mapeando",
    "write_file": "*escrevendo",
    "edit_file": "*editando",
    "create_directory": "criando pasta",
    "run_command": "executando comando",
    "batch": "executando lote",
    "send_message": "mandando mensagem",
    "read_messages": "lendo mensagens do canal",
}

TOOL_VERB_DONE: dict[str, str] = {
    "list_files": "listou",
    "read_file": "leu",
    "read_files": "leu os arquivos",
    "search_text": "buscou",
    "search_symbols": "procurou símbolo",
    "read_symbol": "leu o símbolo",
    "inspect_code": "inspecionou código",
    "project_map": "mapeou",
    "write_file": "escreveu",
    "edit_file": "editou",
    "create_directory": "criou a pasta",
    "run_command": "executou comando",
    "batch": "executou o lote",
    "send_message": "mandou mensagem",
    "read_messages": "leu mensagens do canal",
}

# Tamanho máximo do alvo na linha de andamento (o resto é cortado com "…").
TARGET_LIMIT = 80

# Quantas operações de um `batch` aparecem na linha; o resto vira "(+N)".
BATCH_PREVIEW = 3

# Quantos arquivos de um `read_files` aparecem na linha.
READ_FILES_PREVIEW = 3


def _curto(texto: str, limite: int = TARGET_LIMIT) -> str:
    """Uma linha só, sem quebras, cortada com "…" se passar do limite."""
    limpo = " ".join(str(texto).split())

    if len(limpo) <= limite:
        return limpo

    return limpo[: limite - 1] + "…"


def _texto(args: dict[str, Any], chave: str) -> str:
    valor = args.get(chave)

    return valor.strip() if isinstance(valor, str) else ""


def _positivo(args: dict[str, Any], chave: str) -> int | None:
    valor = args.get(chave)

    if isinstance(valor, bool) or valor is None:
        return None

    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return None

    return numero if numero > 0 else None


def _faixa(args: dict[str, Any]) -> str:
    """Faixa de linhas pedida: `:520-559`, `:520-` ou `:1-40`.

    `offset` é 1-based e `limit` é a quantidade de linhas (ver
    `Workspace.read_file`). Sem `offset`/`limit` não há faixa: o arquivo vai
    inteiro.
    """
    offset = _positivo(args, "offset")
    limit = _positivo(args, "limit")

    if offset is None and limit is None:
        return ""

    inicio = offset or 1

    if limit is None:
        return f":{inicio}-"

    if limit == 1:
        return f":{inicio}"

    return f":{inicio}-{inicio + limit - 1}"


def _alvo_do_lote(args: dict[str, Any], depth: int) -> str:
    """O que o `batch` vai executar: `read_file a.py:10-14, edit_file b.py (+2)`."""
    chamadas = args.get("calls")

    if not isinstance(chamadas, list) or not chamadas:
        return ""

    partes: list[str] = []

    for item in chamadas[:BATCH_PREVIEW]:
        if not isinstance(item, dict):
            continue

        nome = str(item.get("tool") or "").strip()
        if not nome or nome == "batch":
            continue

        alvo = tool_target(nome, item.get("args"), _depth=depth + 1)
        partes.append(f"{nome} {alvo}".strip())

    if not partes:
        return ""

    texto = ", ".join(partes)
    restantes = len(chamadas) - len(partes)

    if restantes > 0:
        texto += f" (+{restantes})"

    return texto


def tool_target(
    name: str,
    arguments: dict[str, Any] | None,
    _depth: int = 0,
) -> str:
    """O alvo da ferramenta (arquivo[:faixa], padrão, comando, lote) em 1 linha."""
    args = arguments if isinstance(arguments, dict) else {}

    if name == "batch":
        # `batch` não pode chamar `batch` (ver ToolBox._batch), mas o teto de
        # profundidade evita laço se algum argumento vier estranho.
        return "" if _depth > 0 else _curto(_alvo_do_lote(args, _depth))

    if name == "read_file":
        caminho = _texto(args, "path")
        return _curto(f"{caminho}{_faixa(args)}") if caminho else ""

    if name == "read_files":
        caminhos = [
            str(item).strip()
            for item in (args.get("paths") or [])
            if str(item).strip()
        ]

        if not caminhos:
            return ""

        mostrados = ", ".join(caminhos[:READ_FILES_PREVIEW])
        restantes = len(caminhos) - READ_FILES_PREVIEW

        if restantes > 0:
            mostrados += f" (+{restantes})"

        limite = _positivo(args, "limit")

        if limite is not None:
            mostrados += f" (até {limite} linhas cada)"

        return _curto(mostrados)

    if name == "search_text":
        pattern = _texto(args, "pattern")
        caminho = _texto(args, "path") or "."
        alvo = f'"{_curto(pattern, 40)}" em {caminho}' if pattern else caminho
        return _curto(alvo)

    if name == "list_files":
        caminho = _texto(args, "path") or "."
        pattern = _texto(args, "pattern")
        return _curto(f"{caminho} ({pattern})" if pattern else caminho)

    if name == "search_symbols":
        return _curto(_texto(args, "pattern"))

    if name == "read_symbol":
        return _curto(_texto(args, "name"))

    if name == "inspect_code":
        return _curto(_texto(args, "query"))

    if name == "project_map":
        return _curto(_texto(args, "path") or ".")

    for chave in ("path", "command"):
        valor = _texto(args, chave)

        if valor:
            return _curto(valor)

    to = args.get("to")

    if isinstance(to, (list, tuple)) and to:
        return _curto(", ".join(str(item) for item in to))

    return ""


def tool_text(
    name: str,
    target: str,
    *,
    done: bool = False,
    took: float | None = None,
) -> str:
    """Frase curta do passo: 'lendo agent.py:520-559' / 'leu agent.py:520-559 (0.0s)'."""
    verb = TOOL_VERB_DONE.get(name, name) if done else TOOL_VERB_NOW.get(name, name)
    text = f"{verb} {target}".strip()

    if done and took is not None:
        text += f" ({took:.1f}s)"

    return text
