"""Named policy limits and stop reasons used by the agent runtime."""

from __future__ import annotations

from typing import Any, Callable

STOP_COMPLETED = "completed"
STOP_MAX_TURNS = "max_turns"
STOP_LLM_ERROR = "llm_error"
# Parada "macias": o turno termina com uma resposta explicando o motivo
# (não é falha — o serviço devolve isso como turno concluído).
STOP_DEADLINE = "deadline"
STOP_STAGNATED = "stagnated"
STOP_TURN_CEILING = "turn_ceiling"
STOP_TOKEN_BUDGET = "token_budget"
STOP_CALL_BUDGET = "call_budget"
STOP_READ_MARATHON = "read_marathon"
# O modelo terminou SEM texto e SEM chamada de ferramenta. Antes isso saía
# como `STOP_COMPLETED` (sucesso) e o chat mostrava só "(resposta vazia)", sem
# erro nenhum. Agora é parada com motivo — e diz se foi corte de tokens.
STOP_EMPTY_REPLY = "empty_reply"
STOP_LLM_TRUNCATED = "llm_truncated"

SOFT_STOPS = frozenset(
    {
        STOP_DEADLINE,
        STOP_STAGNATED,
        STOP_TURN_CEILING,
        STOP_TOKEN_BUDGET,
        STOP_CALL_BUDGET,
        STOP_READ_MARATHON,
        STOP_EMPTY_REPLY,
        STOP_LLM_TRUNCATED,
    }
)

EMPTY_REPLY_MESSAGE = (
    "O modelo terminou a volta sem texto e sem chamada de ferramenta: "
    "nenhuma acao foi executada e nada foi escrito. O provedor nao devolveu "
    "conteudo ({details}). Reformule o pedido em partes menores; se o "
    "modelo gasta tokens em raciocinio, veja HARNESS_MAX_TOKENS "
    "(0 = sem limite)."
)

LLM_TRUNCATED_MESSAGE = (
    "A resposta do modelo foi CORTADA no teto de {limit} token(s) "
    "(finish_reason=length): nao sobrou texto nem chamada de ferramenta "
    "({details}). Defina HARNESS_MAX_TOKENS=0 (sem limite) ou divida o pedido."
)

# Orçamento de contexto (ver Config.max_tool_chars / Config.tool_keep_full).
#
# 8, não 4: a compactação corta em BLOCO (`tool_keep_full` guardados, bloco =
# `tool_keep_full` a mais — ver `_enforce_context`), então com 4 o gatilho era
# "passar de 8 resultados vivos" e o corte jogava 5 de uma vez para o stub. O
# que o modelo tinha acabado de ler evaporava, a cobertura visível caía e a
# volta seguinte pedia o mesmo trecho de novo — cada revivência custa uma ida
# inteira ao LLM (todo o contexto reenviado). Com 8 o gatilho vai para "passar
# de 16" e o corte preserva 8 resultados.
TOOL_KEEP_FULL = 8

# Teto de caracteres do contexto de UM turno (fora o prompt de sistema). É o
# freio de emergência: num turno longo, o contexto é redistribuído para não
# reenviar centenas de KB ao modelo a cada iteração. 0 = sem teto.
#
# 600.000 = medida, não chute: a política se propõe a manter 4 resultados
# inteiros (`TOOL_KEEP_FULL`, ~20k num módulo de 500 linhas lido em faixas de
# 120) MAIS os pins (`TOOL_PIN_TOTAL_SHARE` = 60% do orçamento). Com 40.000
# essa soma passava do próprio teto e o "último recurso" de `_enforce_context`
# soltava TODOS os pins em toda volta: o contexto do turno virava um serrote
# (lia 480 linhas, voltava para 200, relia, voltava para 200) e o turno rodou
# 220 voltas no mesmo arquivo. Em reprodução com os dois módulos do log real
# (tools.py 481 linhas + tool_specs.py 238), o turno só convergia a partir de
# ~45.000; 600.000 dá a folga de uma volta inteira de leituras.
CONTEXT_BUDGET = 600_000

# Argumentos maiores que isso (conteúdo de write_file, listas de batch) viram
# stub quando a mensagem já está fora da janela — o conteúdo está no disco
# (resultado da ferramenta), não precisa voltar inteiro em cada chamada.
ARG_STUB_THRESHOLD = 600

# Retenção por arquivo: além dos últimos `tool_keep_full` resultados, ficam
# inteiros os resultados mais recentes de cada arquivo lido — até
# `TOOL_PIN_FILES` arquivos, `TOOL_PIN_FILE_RESULTS` resultados e
# `TOOL_PIN_FILE_CHARS` caracteres por arquivo, e só quando o resultado é uma
# leitura substancial (`TOOL_PIN_MIN_CHARS`).
#
# Um arquivo é lido em VÁRIAS faixas (não cabe num resultado só: ver
# HARNESS_MAX_TOOL_CHARS) e, sem retenção, cada leitura nova expulsava a
# anterior: o modelo então pedia o mesmo trecho de novo — 133 leituras de
# `tools.py` num turno real, 97% de linhas repetidas. Com a retenção, o que
# ele já leu do arquivo continua no prompt e pedir de novo é barrado como
# LEITURA BLOQUEADA. Resultado pequeno continua virando stub (é barato pedir
# de novo).
#
# O total retido é uma FATIA do orçamento de contexto (`TOOL_PIN_TOTAL_SHARE`):
# um turno de 217 voltas reenviando o prompt inteiro custa muito mais caro que
# manter o arquivo em estudo no contexto. Apertou o orçamento, os pins são
# soltos (`AgentContextMixin._enforce_context`). `TOOL_PIN_FILES = 0` desliga.
#
# `TOOL_PIN_FILE_CHARS` tem de comportar um módulo inteiro JÁ NUMERADO (o
# `read_file` devolve `N: linha`, ~+5 chars por linha): `tools.py` (481 linhas)
# tem 18.149 chars crus e ~20.6k numerado — o teto antigo de 18.000 era MENOR
# que o arquivo em estudo, então o arquivo inteiro nunca cabia num pin e as
# faixas expulsas voltavam a ser pedidas em círculo.
TOOL_PIN_FILES = 6
TOOL_PIN_MIN_CHARS = 1_200
TOOL_PIN_FILE_CHARS = 240_000
TOOL_PIN_FILE_RESULTS = 8
TOOL_PIN_TOTAL_SHARE = 0.6

# Arquivo EM ESTUDO (aquisição sob demanda, ver `agent/inspection.py`): quando o
# turno já pediu pelo menos `STUDIED_FILE_MIN_RESULTS` faixas do mesmo arquivo e
# elas cobrem `STUDIED_FILE_MIN_SHARE` dele, o harness lê o arquivo inteiro UMA
# vez e injeta no prompt de sistema (`messages[0]`), que a compactação nunca
# apaga; os resultados antigos daquele arquivo viram stub. É o que fecha o ciclo
# do log real: o modelo lia `astplan.py` em 7 janelas sobrepostas, cada uma
# apagada pela compactação, e pedia a mesma faixa de novo (24 leituras, 14
# subfaixas de faixas já pedidas).
#
# Só vale para arquivo de código de tamanho útil (`STUDIED_FILE_MIN_CHARS`):
# arquivo pequeno já volta inteiro numa leitura só, e duplicá-lo no prompt
# gastaria tokens sem ganho.
STUDIED_FILE_MIN_RESULTS = 2
STUDIED_FILE_MIN_SHARE = 0.25
STUDIED_FILE_MIN_CHARS = 2_000
STUDIED_FILE_MAX = 3

# Marca dos resultados já compactados (usada para não recomputar e para
# permitir reler o que saiu do contexto).
STUB_PREFIX = "[resultado antigo"

# Mensagem que substitui os argumentos de uma chamada antiga e volumosa.
OMITTED_ARGS = (
    '{{"omitido": "argumentos de {name} omitidos do contexto '
    '({chars} caracteres)"}}'
)

# Nada aqui limita iterações: o agente roda até o modelo responder sem
# ferramenta (ou até `max_turns`, se alguém definir). As travas abaixo são só
# de repetição — servem para não gastar duas vezes o mesmo token — mais o
# freio de estagnação (STAGNATION_LIMIT), que fecha o turno quando as voltas
# param de trazer informação nova.

REPEAT_TOOL_MESSAGE = (
    "Você já chamou {name} com estes mesmos argumentos nesta mensagem e o "
    "resultado está acima no histórico — repetir não muda nada. Use outro "
    "argumento, faça a mudança (write_file/edit_file) ou responda ao usuário."
)

DUPLICATE_RESULT_MESSAGE = (
    "Resultado idêntico ao de uma chamada anterior nesta mensagem ({name}): "
    "nada mudou. Siga com outra ação ou responda ao usuário."
)

STALE_TOOL_MESSAGE = (
    "Você já releu {name} com estes mesmos argumentos nesta mensagem e o "
    "resultado voltou a sair do contexto — reler de novo não acrescenta nada. "
    "Se precisa de um trecho específico, chame com outros argumentos "
    "(read_file com offset/limit, search_text com pattern) ou faça a mudança "
    "(write_file/edit_file) e responda ao usuário."
)

# Cache de resultados já vistos pelo modelo. Replays são permitidos quando a
# compactação removeu o conteúdo, mas o cache tem limites de memória.
MAX_CACHED_TOOL_RESULTS = 64
MAX_CACHED_TOOL_CHARS = 8 * 1024 * 1024

# Voltas seguidas sem NENHUMA informação nova (só avisos de repetição/duplicado):
# freio para o turno terminar com uma resposta em vez de ser cancelado no meio.
# 0 = sem freio.
STAGNATION_LIMIT = 10

# Maratona de leitura: voltas SEGUIDAS que só LEEM/BUSCAM — nada é escrito,
# editado ou executado. O freio de estagnação não pega isso: cada volta traz
# linhas novas, então conta como progresso. O turno real foi a 41 chamadas ao
# modelo (2,3 M de tokens de prompt) lendo 55 faixas sem produzir mudança
# nenhuma. Passando este número de voltas sem AÇÃO, o turno fecha explicando.
# 0 = sem freio.
READ_MARATHON_LIMIT = 16

# Ferramentas que contam como AÇÃO (mudam o mundo): só leitura/busca/listagem
# não encerra a maratona.
ACTION_TOOLS = frozenset(
    {"write_file", "edit_file", "create_directory", "run_command", "send_message"}
)

READ_MARATHON_MESSAGE = (
    "Parei: as últimas {limit} voltas só leram/buscaram código e nada foi "
    "escrito, editado ou executado. O que já foi lido continua no histórico — "
    "decida e aja (write_file/edit_file/run_command) ou responda ao usuário; "
    "peça para continuar se precisar de mais leitura."
)

STAGNATION_STOP_MESSAGE = (
    "Parei porque as últimas voltas não trouxeram dados novos nem uma ação "
    "que alterasse o trabalho. O que já foi feito continua no histórico; "
    "peça para continuar de onde parou."
)

# Teto de voltas do turno (rede de segurança contra laço caro).
#
# As travas existentes são todas de SEQUÊNCIA e nenhuma de TOTAL:
# `stagnation_limit` (10 voltas seguidas sem novidade) e `read_marathon_limit`
# (16 voltas seguidas só lendo) são zeradas por uma única escrita no meio —
# alternar 15 leituras / 1 edição mantém um turno em loop indefinidamente, com
# o contexto inteiro reenviado a cada volta. `max_turns`, `max_turn_tokens` e
# `max_model_calls` também existem, mas chegam `None` (desligados).
#
# 30 é teto de EMERGÊNCIA, não limite de trabalho: um turno normal fecha em
# 5-15 voltas, e trabalho maior se continua com nova mensagem (o histórico
# fica). `max_turns` explícito continua mandando mais que ele; 0 desliga.
TURN_CEILING: int | None = 1000

TURN_CEILING_MESSAGE = (
    "Parei no teto de {limit} voltas deste turno para não rodar em círculo. "
    "O que já foi feito está no histórico — peça para continuar de onde parou "
    "(ou defina HARNESS_MAX_TURNS para um limite próprio)."
)
TOKEN_BUDGET_MESSAGE = (
    "Parei ao atingir o orçamento de {limit} tokens neste turno. "
    "O histórico e o trabalho concluído foram preservados."
)
CALL_BUDGET_MESSAGE = (
    "Parei ao atingir o limite de {limit} chamadas ao modelo neste turno. "
    "O histórico e o trabalho concluído foram preservados."
)

# Avisos de loop: prefixo -> tipo. Servem para o andamento do turno (chat/log)
# dizer "repetido: lendo X" em vez de um "leu X (0.0s)" que esconde o loop.
_LOOP_NOTICES: tuple[tuple[str, str], ...] = (
    ("repetido", REPEAT_TOOL_MESSAGE.split("{name}")[0]),
    ("releitura", STALE_TOOL_MESSAGE.split("{name}")[0]),
    ("duplicado", DUPLICATE_RESULT_MESSAGE.split("{name}")[0]),
)

TRIVIAL_SHELL_RESULT_CHARS = 40

DEADLINE_STOP_MESSAGE = (
    "Parei antes do limite de tempo do turno para não ser cortado no meio. "
    "O que já foi feito está no histórico — peça para continuar de onde parou."
)

OnAssistant = Callable[[str], None]

OnError = Callable[[Exception], None]

OnIteration = Callable[[int], None]

OnToolCall = Callable[[str, dict[str, Any]], None]

OnToolResult = Callable[[str, str], None]

OnToolSkip = Callable[[str, dict[str, Any], str], None]
