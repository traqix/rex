"""OpenAI tool schemas and shared tool-operation constants."""

from __future__ import annotations

import re
from typing import Any

def _spec(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


TOOL_SPECS: tuple[dict[str, Any], ...] = (
    _spec(
        "list_files",
        "Lista arquivos/diretórios (use em vez de Get-ChildItem no shell).",
        {
            "path": {"type": "string"},
            "recursive": {
                "type": "boolean",
                "description": "Desce em subpastas.",
            },
            "pattern": {
                "type": "string",
                "description": "Filtro por nome: *.py, test_*",
            },
        },
        ["path"],
    ),
    _spec(
        "create_directory",
        "Cria diretórios, inclusive aninhados.",
        {"path": {"type": "string"}},
        ["path"],
    ),
    _spec(
        "read_file",
        "Lê um arquivo. Sem offset/limit traz o arquivo inteiro; com eles traz "
        "a faixa numerada (use em arquivo grande).",
        {
            "path": {"type": "string"},
            "offset": {"type": "integer", "description": "1ª linha (1-based)."},
            "limit": {"type": "integer", "description": "Linhas a ler."},
        },
        ["path"],
    ),
    _spec(
        "search_text",
        "Busca texto/regex em arquivo ou pasta (em vez de Select-String/"
        "findstr). Devolve 'caminho:linha: texto'; context=N traz N linhas "
        "antes e depois de cada ocorrência.",
        {
            "pattern": {"type": "string", "description": "Texto ou regex."},
            "path": {"type": "string", "description": "Arquivo ou pasta (padrão: .)."},
            "max_results": {"type": "integer"},
            "ignore_case": {"type": "boolean"},
            "context": {"type": "integer", "description": "Linhas de contexto."},
        },
        ["pattern"],
    ),
    _spec(
        "project_map",
        "Mapa do projeto pelo índice: pastas, arquivos com os símbolos de topo, "
        "imports locais, entradas e testes. Use na 1ª volta em vez de listar "
        "pastas e abrir arquivos para se localizar.",
        {
            "path": {"type": "string", "description": "subpasta (padrão: raiz)"},
            "max_chars": {"type": "integer"},
        },
        [],
    ),
    _spec(
        "search_symbols",
        "Procura funções/métodos/classes no índice do projeto (AST), por nome "
        "— sem abrir arquivo.",
        {
            "pattern": {"type": "string", "description": "Nome ou pedaço do nome."},
            "kind": {"type": "string", "description": "function|method|class"},
            "max_results": {"type": "integer"},
        },
        ["pattern"],
    ),
    _spec(
        "read_symbol",
        "Lê UMA função/classe pelo NOME: o código (aninhadas inclusas) + as "
        "dependências locais que ela chama + quem a usa. Use ANTES de "
        "read_file para 'onde está / como funciona X'.",
        {
            "name": {"type": "string", "description": "nome ou Classe.metodo"},
            "depth": {"type": "integer", "description": "níveis (1 = diretas)"},
            "references": {"type": "boolean", "description": "lista quem chama"},
            "max_chars": {"type": "integer"},
        },
        ["name"],
    ),
    _spec(
        "inspect_code",
        "Localiza um pedido no c\u00f3digo e devolve, numa s\u00f3 opera\u00e7\u00e3o, s\u00edmbolos, "
        "fun\u00e7\u00f5es aninhadas, depend\u00eancias, linhas relevantes e testes prov\u00e1veis. "
        "Use quando a busca exigir mais de uma etapa.",
        {
            "query": {"type": "string", "description": "S\u00edmbolo, identificador, arquivo, erro ou stack trace."},
            "max_chars": {"type": "integer", "description": "Or\u00e7amento da resposta local."},
        },
        ["query"],
    ),
    _spec(
        "web_fetch",
        "Baixa uma pagina http(s) publica e devolve SO o texto util dela (sem "
        "HTML/JS/CSS/menu): titulo, blocos numerados §1..§N e links. Use em vez "
        "de Invoke-WebRequest no shell. O HTML cru fica em .mini-harness/webfetch.",
        {
            "url": {"type": "string", "description": "URL http(s) publica."},
            "max_chars": {
                "type": "integer",
                "description": "Teto de caracteres devolvidos (padrao 8000).",
            },
            "focus": {
                "type": "string",
                "description": "Termo para priorizar os blocos que o citam.",
            },
        },
        ["url"],
    ),
    _spec(
        "read_files",
        "Lê VÁRIOS arquivos numa chamada (evita N voltas ao modelo). Cada um "
        "vem como '=== caminho ==='; limit = linhas por arquivo (padrão 120).",
        {
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Caminhos dos arquivos.",
            },
            "limit": {"type": "integer"},
        },
        ["paths"],
    ),
    _spec(
        "write_file",
        "Cria ou sobrescreve um arquivo de texto.",
        {"path": {"type": "string"}, "content": {"type": "string"}},
        ["path", "content"],
    ),
    _spec(
        "edit_file",
        "Substitui um trecho exato (old_text precisa ser único) por new_text.",
        {
            "path": {"type": "string"},
            "old_text": {"type": "string"},
            "new_text": {"type": "string"},
        },
        ["path", "old_text", "new_text"],
    ),
    _spec(
        "run_command",
        "Executa um comando PowerShell no workspace (para rodar/testar; para "
        "ler use read_file/search_text).",
        {"command": {"type": "string"}},
        ["command"],
    ),
    _spec(
        "batch",
        "Executa VÁRIAS ferramentas em ordem numa única chamada, sem volta "
        "extra ao modelo (use sempre que houver 2+ operações independentes). "
        "Cada item é {tool, args}; devolve o resultado de cada um por índice.",
        {
            "calls": {
                "type": "array",
                "description": "Lista de operações: [{\"tool\": nome, "
                "\"args\": {...}}, ...]",
                "items": {
                    "type": "object",
                    "properties": {
                        "tool": {"type": "string"},
                        "args": {"type": "object"},
                    },
                    "required": ["tool"],
                },
            }
        },
        ["calls"],
    ),
)

# Teto de operações por batch (cada item tem seu próprio resultado).
BATCH_MAX_CALLS = 12

TOOL_NAMES: tuple[str, ...] = tuple(spec["function"]["name"] for spec in TOOL_SPECS)

# Ferramentas extras de quem está numa equipe (canal de mensagens).
BUS_SPECS: tuple[dict[str, Any], ...] = (
    _spec(
        "send_message",
        "Envia mensagem pelo canal da equipe para um participante, "
        "para alguns ou para todos (['*']).",
        {
            "to": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Nomes dos destinatários; use ['*'] para todos.",
            },
            "content": {"type": "string"},
        },
        ["to", "content"],
    ),
    _spec(
        "read_messages",
        "Lê as mensagens não lidas que chegaram no canal para você.",
        {},
        [],
    ),
)

BUS_TOOL_NAMES: tuple[str, ...] = tuple(
    spec["function"]["name"] for spec in BUS_SPECS
)

# Comandos de shell que só leem/buscam: existe ferramenta própria para isso.
SHELL_READ_HINT_PATTERN = re.compile(
    r"\b(Get-Content|Select-String|Get-ChildItem|findstr|type|"
    r"Select-Object\s+-First|head|tail)\b",
    re.IGNORECASE,
)

SHELL_READ_HINT = (
    "\n\n[DICA] Para ler ou buscar arquivos use read_file(path, offset, limit), "
    "search_text(pattern, path), read_files(paths) ou list_files(path, "
    "recursive=True): é uma ferramenta só, sem abrir o PowerShell, e pode ir "
    "junto com outras chamadas na MESMA resposta."
)

# Saída de comando acima disso vai para arquivo; o contexto recebe só um resumo.
SHELL_OUTPUT_FILE_THRESHOLD = 2_000
SHELL_HEAD_LINES = 8
SHELL_TAIL_LINES = 25
TOOLOUT_DIR = ".mini-harness/toolout"

# Quantas linhas do delta de um comando repetido voltam para o contexto.
DELTA_TAIL_LINES = 20

# Marca do bloco de código que o `search_text` anexa (AST local) depois das
# ocorrências. Serve ao modelo (separação visual) e à medição de cobertura, que
# precisa ler as ocorrências ANTES do bloco e as faixas de código DEPOIS dele.
SEARCH_CODE_MARKER = "\n\n--- CÓDIGO RELACIONADO (AST, sem LLM) ---"
