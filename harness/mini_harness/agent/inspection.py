"""Aquisição de contexto pelo harness — o modelo não descobre o código sozinho.

Quatro decisões moram entre o `prepare` do contexto e o laço de ferramentas:

1. **Arquivo citado no pedido** (`astplan.plan_named_files`): se o usuário
   nomeia um `.py` que existe, o harness lê o arquivo ele mesmo (numerado, com
   o mapa de símbolos do que faltar) e injeta em `messages[0]`. Medido antes
   desta correção: com `tools.py` citado pelo nome, o prompt recebia **0 de 481
   linhas** — o contexto lexical gastava seu teto de 6.000 chars em busca
   textual, e o modelo ia buscar o arquivo em 26 voltas (cada uma reenviando o
   prompt inteiro), com os resultados sendo apagados pela compactação depois.
2. **Plano estrutural por AST** (`astplan.plan_inspection`): agora roda SEMPRE
   que o pedido é inspeção de código (`looks_like_code_inspection`). Antes só
   rodava quando o contexto lexical voltava com 0 símbolos — um único símbolo
   achado pela busca textual desligava o índice inteiro. Os símbolos já
   entregues (lexical ou arquivo citado) são pulados via `skip`: nada de código
   repetido no prompt.
3. **Cobertura sincera**: as faixas que os dois blocos entregaram entram na
   cobertura de leitura do turno (com o total de linhas do arquivo), então
   pedir de novo aquele trecho é barrado antes de gastar uma volta.
4. **Arquivo em estudo, sob demanda** (`materialize_studied_files`): no meio do
   turno, quando o modelo já pediu 2+ faixas do mesmo arquivo e elas cobrem 25%
   dele, o harness lê o arquivo inteiro UMA vez, injeta em `messages[0]` e
   troca os resultados antigos daquele arquivo por stub. Era o ciclo do log
   real (24 leituras de `astplan.py`, 14 subfaixas de faixas já pedidas): a
   compactação apagava a janela, a cobertura caía e a mesma faixa era liberada
   de novo.

Como o texto vai para `messages[0]` (prompt de sistema), a compactação do turno
(`AgentContextMixin._compact`, que só troca mensagens `role: tool` por stub)
nunca o apaga: é o oposto do que acontecia com o código que chegava por
`read_file`.

São funções de módulo (recebem o agente) pelo mesmo motivo de `read_policy.py`:
o laço do turno fica legível e os arquivos respeitam o teto de linhas.
"""

from __future__ import annotations

from typing import Any

from ..astplan import looks_like_code_inspection
from ..readplan import FILE_PLAN_CHARS, file_block, prefetch_reads, totals_from_text
from ..webcoverage import deliveries_from_text, record_delivery
from ..workspace import WorkspaceError
from .constants import (
    STUDIED_FILE_MAX,
    STUDIED_FILE_MIN_CHARS,
    STUDIED_FILE_MIN_RESULTS,
    STUDIED_FILE_MIN_SHARE,
    STUB_PREFIX,
)


def _merge_ranges(
    agent,
    ranges,
    context_coverage: dict[str, list[tuple[int, int]]],
    read_versions: dict[str, tuple[int, ...]],
) -> int:
    """Registra faixas entregues na cobertura do turno (com a versão do arquivo).

    A versão (`file_version`) é o que invalida a cobertura quando o arquivo
    muda: sem ela, uma edição seguida de leitura legítima ficaria barrada.
    """
    registradas = 0

    for path, start, end in ranges:
        agent._merge_coverage(context_coverage, path, int(start), int(end))
        signature = agent.toolbox.workspace.file_version(path)

        if signature is not None:
            read_versions[agent._coverage_path(path)] = signature

        registradas += 1

    return registradas


def attach_inspection_plan(
    agent,
    query: str,
    pack: Any,
    context_coverage: dict[str, list[tuple[int, int]]],
    read_versions: dict[str, tuple[int, ...]],
    metrics: dict[str, int],
    context_totals: dict[str, int] | None = None,
) -> bool:
    """Anexa ao prompt o que o harness conseguiu ler sem LLM (True se anexou)."""
    # `pack is None` significa que o `ContextPlanner` não rodou (builder ausente
    # ou com falha): aí o índice precisa ser atualizado antes do plano.
    atualizar_indice = pack is None
    blocos: list[str] = []
    arquivos: list[str] = []
    simbolos: list[str] = []

    arquivo_plano = None
    planejar_arquivos = getattr(agent.toolbox, "file_plan", None)

    if callable(planejar_arquivos):
        try:
            arquivo_plano = planejar_arquivos(query, refresh=atualizar_indice)
        except Exception:  # contexto local nunca derruba o turno
            arquivo_plano = None

    if arquivo_plano is not None and arquivo_plano.text:
        blocos.append(arquivo_plano.text)
        arquivos.extend(arquivo_plano.files)
        simbolos.extend(arquivo_plano.symbols)
        metrics["file_plan"] = 1
        metrics["file_plan_files"] = len(arquivo_plano.files)
        metrics["file_plan_chars"] = len(arquivo_plano.text)
        metrics["file_plan_ranges"] = _merge_ranges(
            agent, arquivo_plano.ranges, context_coverage, read_versions
        )

        if context_totals is not None:
            for path, total in totals_from_text(arquivo_plano.text).items():
                context_totals[agent._coverage_path(path)] = int(total)

    plano = None
    planejar_simbolos = getattr(agent.toolbox, "inspection_plan", None)

    if callable(planejar_simbolos) and looks_like_code_inspection(query):
        # O que já está no prompt não volta: símbolos do contexto lexical e os
        # do bloco de arquivo citado ficam de fora do plano.
        pular = [str(item) for item in (getattr(pack, "symbols", ()) or ())]
        pular.extend(simbolos)

        try:
            plano = planejar_simbolos(query, refresh=atualizar_indice, skip=pular)
        except Exception:
            plano = None

    if plano is not None and plano.text:
        blocos.append(plano.text)
        arquivos.extend(plano.files)
        simbolos.extend(plano.symbols)
        metrics["inspection_plan"] = 1
        metrics["inspection_plan_symbols"] = len(plano.symbols)
        metrics["inspection_plan_chars"] = len(plano.text)
        metrics["inspection_plan_ranges"] = _merge_ranges(
            agent,
            [
                (item["path"], item["start"], item["end"])
                for item in prefetch_reads(plano, context_coverage)
            ],
            context_coverage,
            read_versions,
        )

        if context_totals is not None:
            for path, start, end in plano.ranges:
                total = totals_from_text(plano.text).get(path)
                if total is not None:
                    context_totals[agent._coverage_path(path)] = int(total)

    # URL citada no pedido: o harness baixa e filtra ANTES da 1ª volta ao
    # modelo (`webplan.plan_web`), em vez de esperar o modelo chamar
    # `web_fetch`. Sem URL no pedido a chamada é regex-only — nenhuma rede.
    web = None
    planejar_web = getattr(agent.toolbox, "web_plan", None)

    if callable(planejar_web):
        try:
            web = planejar_web(query)
        except Exception:  # rede nunca derruba o turno
            web = None

    if web is not None and getattr(web, "text", ""):
        blocos.append(web.text)
        metrics["web_plan"] = 1
        metrics["web_plan_urls"] = len(getattr(web, "urls", ()) or ())
        metrics["web_plan_chars"] = len(web.text)
        # Cobertura por URL: a página já está em `messages[0]` (que a
        # compactação nunca apaga), então o `web_fetch` da mesma URL é barrado
        # enquanto aquele extrato continuar visível — nada de rebaixar tudo.
        metrics["web_plan_ranges"] = 0

        for url, entregues, total in deliveries_from_text(web.text):
            if record_delivery(
                context_coverage, context_totals, url, entregues, total
            ):
                metrics["web_plan_ranges"] = int(metrics["web_plan_ranges"]) + 1

    if not blocos:
        return False

    texto = "\n\n".join(blocos)
    agent.messages[0]["content"] += "\n\n" + texto

    metrics["context_chars"] = int(metrics.get("context_chars", 0)) + len(texto)
    metrics["context_files"] = max(
        int(metrics.get("context_files", 0)),
        len(dict.fromkeys(arquivos)),
    )
    metrics["context_symbols"] = len(
        dict.fromkeys(
            [
                str(item)
                for item in (getattr(pack, "symbols", ()) or ())
            ]
            + [str(item) for item in simbolos]
        )
    )

    return True


# ----------------------------------------------------------------------
# Arquivo em estudo: aquisição sob demanda DURANTE o turno
# ----------------------------------------------------------------------

def _turn_reads(agent) -> tuple[dict[str, str], dict[str, int], set[str]]:
    """Caminho real, nº de leituras e quais vieram CORTADAS (continua depois)."""
    caminhos: dict[str, str] = {}
    contagem: dict[str, int] = {}
    truncados: set[str] = set()

    for mensagem in agent.messages[agent._turn_start :]:
        if mensagem.get("role") != "tool":
            continue

        chamada = agent._call_arguments.get(str(mensagem.get("tool_call_id") or ""))

        if chamada is None:
            continue

        nome, argumentos = chamada

        if nome == "read_file":
            alvos = [str(argumentos.get("path") or "")]
        elif nome == "read_files":
            alvos = [str(item) for item in (argumentos.get("paths") or [])]
        else:
            continue

        cortado = "… continua; use offset=" in str(mensagem.get("content") or "")

        for alvo in alvos:
            if not alvo:
                continue

            chave = agent._coverage_path(alvo)
            caminhos.setdefault(chave, alvo)
            contagem[chave] = contagem.get(chave, 0) + 1

            if cortado:
                truncados.add(chave)

    return caminhos, contagem, truncados


def _stub_turn_results(agent, chave: str) -> int:
    """Troca por stub os resultados de leitura deste arquivo no turno.

    Os dicts da lista são os mesmos objetos (a fatia copia a lista, não o
    conteúdo), então a troca vale para o contexto enviado ao modelo. NÃO entra
    em `_stubbed_keys`: o bloco injetado em `messages[0]` cobre o arquivo
    inteiro, então a releitura deve ser barrada pela cobertura — não restaurada
    do cache (o que duplicaria o mesmo texto no prompt).
    """
    trocados = 0

    for mensagem in agent.messages[agent._turn_start :]:
        if mensagem.get("role") != "tool":
            continue

        chamada = agent._call_arguments.get(str(mensagem.get("tool_call_id") or ""))

        if chamada is None or chamada[0] not in {"read_file", "read_files"}:
            continue

        nome, argumentos = chamada

        if nome == "read_file":
            alvos = [str(argumentos.get("path") or "")]
        else:
            alvos = [str(item) for item in (argumentos.get("paths") or [])]

        if chave not in {agent._coverage_path(alvo) for alvo in alvos if alvo}:
            continue

        conteudo = str(mensagem.get("content") or "")

        if conteudo.startswith(STUB_PREFIX):
            continue

        mensagem["content"] = (
            f"{STUB_PREFIX} de {nome} omitido — o arquivo inteiro está no "
            f"bloco ARQUIVO EM ESTUDO, no início do contexto "
            f"({len(conteudo)} caracteres)]"
        )
        trocados += 1

    return trocados


def materialize_studied_files(
    agent,
    read_coverage: dict[str, list[tuple[int, int]]],
    read_totals: dict[str, int],
    context_coverage: dict[str, list[tuple[int, int]]],
    read_versions: dict[str, tuple[int, ...]],
    metrics: dict[str, int],
    context_totals: dict[str, int] | None = None,
) -> int:
    """Injeta no prompt o arquivo que o turno está estudando (sob demanda).

    Gatilho: o turno já pediu `STUDIED_FILE_MIN_RESULTS` faixas do arquivo e
    elas cobrem `STUDIED_FILE_MIN_SHARE` dele. A partir daí o texto inteiro
    vive em `messages[0]` (a compactação só mexe em `role: tool`), a faixa toda
    entra na cobertura e os resultados antigos daquele arquivo viram stub — o
    modelo para de pedir a mesma janela a cada volta.

    Devolve quantos arquivos foram injetados nesta chamada.
    """
    materializados = getattr(agent, "_materialized_files", None)

    if materializados is None:
        materializados = {}
        agent._materialized_files = materializados

    if len(materializados) >= STUDIED_FILE_MAX:
        return 0

    caminhos, contagem, truncados = _turn_reads(agent)
    workspace = agent.toolbox.workspace
    dica = getattr(agent.toolbox, "_symbol_hint", None)
    injetados = 0

    for chave, ranges in list(read_coverage.items()):
        if len(materializados) >= STUDIED_FILE_MAX:
            break

        total = read_totals.get(chave)

        if not total:
            continue

        # Dois gatilhos: (1) o turno já voltou 2+ vezes ao arquivo cobrindo 25%
        # dele; (2) a leitura veio CORTADA ("… continua; use offset=N") — o
        # próximo passo do modelo seria pedir o resto, então o harness lê o
        # arquivo inteiro agora, na mesma volta.
        cortado = chave in truncados

        if contagem.get(chave, 0) < STUDIED_FILE_MIN_RESULTS and not cortado:
            continue

        entregues = sum(max(0, fim - inicio + 1) for inicio, fim in ranges)

        if not cortado and entregues / max(1, total) < STUDIED_FILE_MIN_SHARE:
            continue

        path = caminhos.get(chave)

        if not path:
            continue

        try:
            alvo = workspace.resolve(path)
            tamanho = alvo.stat().st_size
        except (WorkspaceError, OSError):
            continue

        if not alvo.is_file() or alvo.suffix.lower() != ".py":
            continue

        # arquivo pequeno já volta inteiro numa leitura: duplicar no prompt não
        # traz informação nova, só tokens
        if tamanho < STUDIED_FILE_MIN_CHARS:
            continue

        assinatura = workspace.file_version(path)

        if materializados.get(chave) == assinatura:
            continue

        bloco = file_block(
            workspace, None, path, max_chars=FILE_PLAN_CHARS, hint_for=dica
        )

        if bloco is None:
            continue

        texto, inicio, final, _ = bloco
        rotulo = "ATUALIZADO" if chave in materializados else "EM ESTUDO"
        agent.messages[0]["content"] += (
            f"\n\n== ARQUIVO {rotulo} ({path}, {total} linhas) — o harness leu o "
            f"arquivo inteiro porque o turno já pediu {contagem[chave]} faixas "
            f"dele; o texto abaixo não é compactado e não precisa de read_file ==\n"
            f"{texto}"
        )
        materializados[chave] = assinatura
        injetados += 1
        metrics["file_materialized"] = int(metrics.get("file_materialized", 0)) + 1
        metrics["file_materialized_chars"] = int(
            metrics.get("file_materialized_chars", 0)
        ) + len(texto)
        _merge_ranges(agent, [(path, inicio, final)], context_coverage, read_versions)

        if context_totals is not None:
            context_totals[agent._coverage_path(path)] = int(total)

        _stub_turn_results(agent, chave)

    return injetados
