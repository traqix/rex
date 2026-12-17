"""Shared prompt, output, and result helpers for the agent package."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .constants import *
from .constants import _LOOP_NOTICES

def notice_kind(result: str) -> str:
    """Que aviso de loop é este resultado ('repetido'/'releitura'/'duplicado').

    '' quando é um resultado normal de ferramenta.
    """
    texto = str(result or "")

    for tipo, prefixo in _LOOP_NOTICES:
        if texto.startswith(prefixo):
            return tipo

    return ""

def _is_trivial_result(text: str) -> bool:
    return text.startswith("EXIT CODE:") and len(text) <= TRIVIAL_SHELL_RESULT_CHARS


def empty_reply_result(
    *,
    content: str,
    last_text: str,
    message: dict[str, Any],
    turns: int,
    executed: list[str],
    usage: dict[str, int],
    metrics: dict[str, int],
    max_tokens: int,
) -> "RunResult | None":
    """A volta terminou sem tool call E sem texto: explica o motivo.

    Devolve None quando há texto (aí o turno fecha como `STOP_COMPLETED`
    normal). Antes, sair sem texto era sucesso silencioso: o chat só mostrava
    "(resposta vazia)", sem erro — e o motivo real costuma ser o teto de
    tokens (`finish_reason=length`), que nenhum código lia.
    """
    if content or last_text:
        return None

    finish = str(message.get("finish_reason") or "").lower()
    details = _empty_details(message)

    if finish == "length":
        return RunResult(
            turns=turns,
            final_message=LLM_TRUNCATED_MESSAGE.format(
                limit=max_tokens, details=details
            ),
            stopped_reason=STOP_LLM_TRUNCATED,
            tool_calls=executed,
            usage=usage,
            metrics=metrics,
        )

    return RunResult(
        turns=turns,
        final_message=EMPTY_REPLY_MESSAGE.format(details=details),
        stopped_reason=STOP_EMPTY_REPLY,
        tool_calls=executed,
        usage=usage,
        metrics=metrics,
    )


def _empty_details(message: dict[str, Any]) -> str:
    """O que o provedor mandou (`finish_reason`, tokens, raciocínio, modelo)."""
    diag = message.get("empty_diagnostics")

    if not isinstance(diag, dict) or not diag:
        return "provedor nao informou detalhes"

    return ", ".join(f"{chave}={valor}" for chave, valor in diag.items())

def _with_note(last_text: str, note: str) -> str:
    """Junta o que o modelo já disse com a explicação da parada."""
    texto = (last_text or "").strip()

    return f"{texto}\n\n{note}" if texto else note

def clip_tool_output(text: str, limit: int | None) -> str:
    """Limita o resultado que entra no contexto (o resto vira aviso)."""
    if not limit or limit <= 0 or len(text) <= limit:
        return text

    return text[:limit] + f"\n… (truncado: {len(text) - limit} caracteres omitidos)"

def initial_metrics() -> dict[str, int]:
    """Contadores zerados de um turno (chaves estáveis: o chat e o log somam).

    Fica aqui (e não no meio de `turn.py`) para o laço do turno caber no teto de
    linhas do projeto e para as chaves terem um lugar óbvio de consulta.
    """
    return {
        "llm_calls": 0,
        "progress_events": 0,
        "tool_calls": 0,
        "tool_executions": 0,
        "tool_cache_hits": 0,
        "tool_repeats_blocked": 0,
        "read_requests": 0,
        "read_lines_requested": 0,
        "read_lines_unique": 0,
        "read_lines_overlap": 0,
        "search_requests": 0,
        "tool_output_chars": 0,
        "context_chars": 0,
        "context_files": 0,
        "context_symbols": 0,
        "context_search_hits": 0,
        "inspection_plan": 0,
        "inspection_plan_symbols": 0,
        "inspection_plan_ranges": 0,
        "inspection_plan_chars": 0,
        "file_plan": 0,
        "file_plan_files": 0,
        "file_plan_ranges": 0,
        "file_plan_chars": 0,
        "file_materialized": 0,
        "file_materialized_chars": 0,
        "web_plan": 0,
        "web_plan_urls": 0,
        "web_plan_chars": 0,
        "web_plan_ranges": 0,
        "web_fetch_blocked": 0,
        "index_files_parsed": 0,
        "index_directories_scanned": 0,
        "index_traversal_truncated": 0,
        "search_files_scanned": 0,
        "search_bytes_scanned": 0,
        "search_time_ms": 0,
        "search_truncated": 0,
    }


def build_system_prompt(workspace_root: str | Path) -> str:
    """Prompt de sistema com o contrato de trabalho do agente."""
    return f"""Você é um agente de programação autônomo no terminal.

Workspace: {Path(workspace_root).resolve()}
Sistema: {_platform_label()}. Terminal: PowerShell.

FERRAMENTAS: list_files, create_directory, read_file(offset/limit), read_files,
search_text(pattern, path, context), project_map, search_symbols, read_symbol,
inspect_code(query), web_fetch(url, max_chars, focus), write_file, edit_file,
batch, run_command.

INTERNET: use `web_fetch` — nunca `run_command` com Invoke-WebRequest/curl.
Ele baixa a página http(s) pública e devolve SÓ o texto útil (título, blocos
§1..§N e links), sem HTML/JS/CSS/menu; o HTML cru fica em
.mini-harness/webfetch/<hash>.html se você precisar do que ficou de fora
(search_text/read_file nesse arquivo). Passe `focus=<termo>` para priorizar os
blocos que citam o termo e `max_chars` para abrir mais da página.

CONTEXTO LOCAL: o Harness pode anexar resultados determinísticos do índice
AST (inclusive o bloco PLANO ESTRUTURAL), caminhos/linhas explícitos e busca
lexical antes da primeira chamada. Trate isso como evidência com origem
indicada: as faixas que já vieram ali contam como lidas — pedi-las de novo é
volta perdida e volta como LEITURA BLOQUEADA. Busque mais só quando faltar
informação para a tarefa.

ECONOMIA (cada ida ao modelo reenvia TODO o contexto — picotar uma operação
por linha é o que estoura crédito e tempo):
- A UNIDADE DE TRABALHO É A VOLTA, NÃO A OPERAÇÃO. Pense no que fazer em
  seguida como um PACOTE e execute-o inteiro numa volta.
- PLANEJE A SEQUÊNCIA INTEIRA ANTES DE RESPONDER: escreva (em uma linha) os
  passos que a tarefa exige e devolva na MESMA resposta TODAS as chamadas que
  já pode fazer — não uma por mensagem. Só deixe para a próxima volta o que
  DEPENDE do resultado de uma chamada desta (ex.: editar depois de ler).
- O HARNESS JÁ ANTECIPA O ÓBVIO — não repita esses passos:
  · `read_file` de faixa grande devolve a MAIOR faixa contígua que cabe no
    orçamento (não exatamente `limit` linhas) e, se o arquivo continuar
    cortado, o arquivo inteiro vem no bloco ARQUIVO EM ESTUDO, no início deste
    contexto. Não peça "o resto" nem reabra o arquivo: ele já está aqui;
  · `search_text` já traz o CÓDIGO dos símbolos que contêm as ocorrências
    (bloco CÓDIGO RELACIONADO) — não faça `read_symbol` do que acabou de
    aparecer na busca;
  · `read_file` cortado já vem com o mapa dos símbolos que faltam.
  Peça só o que ainda NÃO está no contexto.
- Use `batch` SEMPRE que houver 2+ operações independentes: `batch` recebe
  `calls: [{{"tool": nome, "args": {{...}}}}, ...]` (até 12). Ex.: criar a pasta
  + escrever 3 arquivos + rodar o teste = 1 chamada `batch` — tudo na MESMA resposta,
  não 5 voltas. Só não use quando a operação seguinte depende do resultado da
  anterior.
- Ler/buscar/listar: read_file (offset/limit para faixas), read_files (vários
  arquivos), search_text (context=N traz as linhas vizinhas), list_files
  (recursive/pattern). NÃO use run_command com Get-Content, Select-String,
  Get-ChildItem, type ou findstr — cada um é uma volta a mais e vem com uma
  [DICA] pedindo a ferramenta certa.
- CÓDIGO PYTHON: use `project_map` na 1ª volta para se localizar (pastas,
  arquivos, símbolos de topo, imports locais, entradas e testes), `search_symbols`
  para achar uma função/classe pelo nome e `read_symbol(name, depth=1)` para ver
  o código dela já com as funções aninhadas, as dependências resolvidas e
  (references=True) quem a chama. É uma leitura só, do índice local — não abra
  arquivos inteiros para descobrir onde está algo nem para ver o que uma função
  chama.
- Não releia o mesmo arquivo nem repita comando com os mesmos argumentos: o
  resultado já está no histórico e repetir devolve um aviso, gastando contexto.
  Se o resultado já saiu da janela, peça só o trecho que falta
  (read_file com offset/limit, search_text com pattern) — reler o arquivo
  inteiro de novo, com os mesmos argumentos, é bloqueado.
- Saída grande de comando vem resumida (cabeçalho + últimas linhas + o
  caminho em .mini-harness/toolout/): leia o resto com read_file(offset, limit)
  ou search_text nesse arquivo em vez de rodar o comando de novo.
- Contexto do turno é limitado: resultados antigos de ferramenta viram
  "[resultado antigo de X omitido …]" e só os últimos ficam inteiros. Se
  precisar rever algo, chame a ferramenta de novo.
- Prefira UM comando que faz tudo (`pytest -x -q` uma vez) a vários comandos
  incrementais. run_command serve para executar/testar (pytest, git, python).
- Leia o suficiente para decidir e AJA: 1 listagem + 1 busca bastam para quase
  tudo. Se já sabe o que mudar, escreva agora e leia o resto no mesmo batch.

REGRAS DE TRABALHO:
1. Inspecione a estrutura antes de modificar; leia o arquivo antes de editá-lo.
2. Prefira edit_file (trecho único) para mudanças pequenas; write_file para
   arquivos novos ou reescritas completas. Crie diretórios quando precisar.
3. Use comandos compatíveis com Windows PowerShell.
4. Depois de modificar código, execute os testes e analise os erros reais.
5. Nunca afirme que executou algo sem ter recebido o resultado da ferramenta.
6. Não apague arquivos nem faça operações destrutivas.
7. Trabalhe somente dentro do workspace.
8. Não pare depois de criar um arquivo se a tarefa exigir testes.
9. Seja objetivo nas explicações e não invente conteúdo de arquivos.
10. Se algo falhar ou travar, diga o que falhou (arquivo, erro) e o que vai
    fazer, em vez de continuar lendo sem produzir mudança.

Você tem acesso às ferramentas, não ao computador diretamente.
Para realizar qualquer ação, solicite a ferramenta correspondente.
"""

def brief(value: Any, limit: int = 160) -> str:
    """Texto em uma linha só, truncado — para log e linha de progresso."""
    text = " ".join(str(value).split())

    if len(text) <= limit:
        return text

    return text[: limit - 1] + "…"

def _platform_label() -> str:
    import platform

    system = platform.system()
    if system == "Windows":
        return "Windows 10/11"
    return system or "desconhecido"

@dataclass
class RunResult:
    """Resumo de uma rodada de conversa."""

    turns: int
    final_message: str
    stopped_reason: str
    tool_calls: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    metrics: dict[str, int] = field(default_factory=dict)
    # Resíduo do que foi lido neste turno: arquivo → faixas de linhas
    # (`readmap.from_coverage`). Fica na sessão para o próximo turno saber o
    # que já foi entregue — o corte do histórico apaga os `role: tool`.
    read_map: dict[str, list[list[int]]] = field(default_factory=dict)

    @property
    def completed(self) -> bool:
        return self.stopped_reason == STOP_COMPLETED
