# Mapa de comunicação e pontos de travamento — mini-harness

Documento de estudo. Tudo abaixo foi lido no código (nomes de arquivo e linha
conferidos em `harness/mini_harness/`). Legenda:

- ⏱ = relógio/timeout (espera com prazo)
- ⛔ = travamento (espera sem prazo, processo preso, ou volta que não sai)
- 🔒 = bloqueio lógico (a ferramenta se recusa a executar e devolve aviso)
- 🛑 = freio (o turno termina e devolve uma resposta explicando)
- ♻️ = reciclagem (cache / cobertura / histórico entre turnos)

---

## 1. Processos e canais

```
 ┌──────────────────────────────┐
 │ python client.py  (chat)     │   client_repl.py / client_api.py
 │  · lê o prompt do usuário    │
 │  · espera o turno em thread  │
 │  · imprime eventos+uso+métricas
 └──────────────┬───────────────┘
                │ HTTP 127.0.0.1:8765  (urllib, 1 POST por turno)
                │ POST /sessions/{id}/messages
                ▼
 ┌──────────────────────────────────────────────┐
 │ python service.py   (nunca reinicia)         │  service/server.py
 │  · FastAPI/uvicorn                           │
 │  · SessionStore ── .mini-harness/sessions/   │  (1 JSON por sessão)
 │  · Watcher ────── vigia plugins/ + mini_harness/  (hot reload)
 │  · WorkerManager / WorkerPool ── 1..N slots  │  service/manager_common.py
 └──────────────┬───────────────────────────────┘
                │ JSON-lines: stdin (job) / stdout (ready, progress, result)
                ▼
 ┌──────────────────────────────────────────────┐
 │ worker subprocesso (descartável, sem estado) │  service/worker.py
 │  `python -m mini_harness.service.worker`      │
 │  · Runner.handle(job)                        │  service/runner.py
 │  · ToolBox + Agent (1 turno por vez)          │
 └───────┬───────────────────────┬──────────────┘
         │ HTTPS (OpenRouter)    │ subprocess
         ▼                       ▼
 ┌───────────────────┐   ┌──────────────────────┐
 │ LLM (llm.py)      │   │ PowerShell (shell.py)│
 │ timeout 120s      │   │ timeout 120s         │
 │ max_retries 2     │   │ authorizer (approve) │
 └───────────────────┘   └──────────────────────┘
```

Caminho alternativo (sem serviço): `python agent.py` → `cli.py::repl` → o mesmo
`Agent` **no mesmo processo**. Diferença que importa: no CLI o `Agent.messages`
cresce entre turnos (tudo, inclusive `role: tool`); no serviço o histórico
enviado ao modelo é filtrado (ver §5).

---

## 2. Um turno, com todos os relógios

```
usuário digita
  │
  │ 1) cliente: ServiceClient.send()
  │    · request_timeout = 0 (client_api.py:107-114) → urllib SEM prazo
  │    · max_wait        = 120s para retry de conexão/HTTP 425/429/503
  │    · timed_out NÃO é repetido (não manda a mensagem 2x)      ⏱ / ⚠
  ▼
HTTP POST /sessions/{id}/messages                     server.py:391
  │ 2) monta o job:
  │      history = _tail_history(state.history, history_limit=40)
  │      channel_state, agent_histories, options(auto, allow_dangerous, model)
  │                                                    server.py:415
  ▼
manager.call(job)  ────────────────────────►  pool._acquire(turn_timeout)
  │ 3) com --workers 1 todo turno é serializado: 1 slot só   ⛔ pool.py:67-83
  │    "nenhum worker livre em Ns" → WorkerTimeout            pool.py:83
  ▼
WorkerProcess.call(job, timeout=call_timeout=turn_timeout)   manager_common.py:288
  │ 4) escreve a linha JSON no stdin do worker
  │    _await("result", timeout=turn_timeout)                  manager_common.py:241
  │    · WorkerTimeout → HTTP 504 (server.py:456)
  │    · worker morto  → HTTP 503 (server.py:463)
  │    · cancelado    → HTTP 409 (server.py:444)
  ▼
worker.serve()  loop linha a linha                            worker.py:104-160
  │ 5) Runner.handle(job) → Agent.run(message)  (1 job por vez no worker)
  ▼
Agent.run  → deadline = turn_deadline(turn_timeout)           worker_support.py
  │              = monotonic + max(5, turn_timeout - 25)      TURN_MARGIN worker.py:62
  │            ⏱ no laço: `if time.monotonic() >= self.deadline` → STOP_DEADLINE
  │                                                           turn.py:208
  ▼
laço (ver §3)
  │ 6) cada iteração: llm.complete() ⏱ timeout 120s, retries 2 → LLMError
  │ 7) cada run_command: shell.communicate(timeout=120)        ⏱ shell.py:240
  ▼
resultado do turno
  │ 8) runner devolve {reply, events, usage, metrics, stopped_reason}
  │    ok = completed OU stopped_reason ∈ SOFT_STOPS (runner.py)
  │    se NÃO ok → HTTP 502 e a resposta NÃO entra no histórico  server.py:476
  ▼
serviço: store.append(user) + store.append(assistant) + save_agent_state
  │ 9) cada append grava o JSON da sessão em disco (2x por turno)
  ▼
cliente imprime: eventos, uso, métricas e  out(reply or "(resposta vazia)")
                                                            client_repl.py:311
```

`stopped_reason` **não é impresso** pelo cliente → hoje não dá para distinguir
na tela "modelo respondeu vazio" de "freou por X".

---

## 3. Laço do turno (Agent.run) — onde cada volta pode morrer

```
┌─ início do turno ─────────────────────────────────────────────────────┐
│ messages[0] = system_prompt                      (reset a cada turno)  │
│ build_context(texto)  →  ContextPlanner (retrieval.py)                │
│   · paths citados que EXISTEM (≤4)                                     │
│   · termos: identificador ≥4, fora de stopwords, com "_" ou camelCase  │
│     ou ≥7 chars (≤8) → símbolos com score ≥10 (≤4)                    │
│   · testes relacionados (≤2) · path:linha (≤5)                          │
│   · busca textual: 40 arq / 4MB / 16 hits / 0,35s                      │
│   → teto 6.000 chars → messages[0] += "CONTEXTO LOCAL PRÉ-CARREGADO"   │
│ attach_inspection_plan (agent/inspection.py)                           │
│   · plan_named_files: .py citado → lê inteiro numerado (≤40k, ≤3 arq)  │
│   · plan_inspection: só se looks_like_code_inspection(query) → 6.000   │
└────────────────────────────────────────────────────────────────────────┘
              ▼
        ┌─────────────┐
   ┌───►│  volta N    │
   │    └─────┬───────┘
   │          ├─ ⏱ max_turn_tokens?   → 🛑 STOP_TOKEN_BUDGET
   │          ├─ ⏱ max_model_calls?   → 🛑 STOP_CALL_BUDGET
   │          ├─ ⏱ max_turns?         → 🛑 STOP_MAX_TURNS
   │          ├─ ⏱ turn_ceiling?      → 🛑 STOP_TURN_CEILING  (default OFF)
   │          ├─ ⏱ deadline?          → 🛑 STOP_DEADLINE      turn.py:208
   │          ▼
   │     llm.complete(messages, specs)
   │          └─ exceção → 🛑 STOP_LLM_ERROR
   │     message.tool_calls vazio?  ──► 🛑 STOP_COMPLETED
   │                                    final_message = last_text
   │                                    (pode ser "" → "(resposta vazia)") turn.py:276
   │     senão, para cada chamada (em ordem):
   │        ver §4 (travas por chamada)
   │          ▼
   │     fim da volta:
   │        materialize_studied_files()  ♻️  turn.py:534
   │            2+ faixas do mesmo .py e ≥25% (ou leitura cortada)
   │            → lê o arquivo inteiro (≤40k) para messages[0], stub dos antigos
   │        _enforce_context()           ♻️  turn.py:543
   │            compacta em blocos, pins por arquivo, orçamento 600k
   │        stagnant = (nada novo ? +1 : 0)   ─► ≥10  → 🛑 STOP_STAGNATED   turn.py:553
   │        maratona = (ação ? 0 : +1)        ─► ≥16  → 🛑 STOP_READ_MARATHON turn.py:551/566
   └────────┴──── (loop)
```

`ACTION_TOOLS` (zeram a maratona) = `write_file, edit_file, create_directory,
run_command, send_message` (constants.py:155) — e `batch` que contenha um deles.

---

## 4. Travas por chamada de ferramenta (o que não "volta")

```
tool_call (nome, args JSON)
   │
   ├─ JSON inválido ─────────────► resultado = "Argumentos inválidos (JSON)…"
   │                                (conta como informação nova)
   │
   ├─ chave = (nome, args)         turn.py:350
   │    ├─ arquivo mudou desde a última leitura?  → libera chave + cache
   │    ├─ chave ∈ seen_calls ────► 🔒 "Você já chamou … repetir não muda nada"  turn.py:354
   │    ├─ revivendo? (stub no contexto)
   │    │     ├─ 1ª vez ────────► ♻️ devolve do _result_cache (não executa)
   │    │     └─ 2ª vez ────────► 🔒 "Você já releu …" (STALE_TOOL_MESSAGE)  turn.py:368
   │    └─ executa mesmo assim:
   │         ▼
   │      intercept_reads (só read_file / read_files)  tools.py:423
   │         ├─ faixa já VISÍVEL no contexto ─► 🔒 "LEITURA BLOQUEADA"  read_policy.py:69-95
   │         │        (visível = recalculado das mensagens vivas, sem stubs)
   │         ├─ parcialmente visível ────────► devolve só as linhas novas
   │         │        "Linhas já entregues anteriormente foram omitidas (faixas …)"
   │         └─ executa
   │      tools.execute(nome, args)                    tools.py:434
   │         ├─ batch → até 12 itens em ordem (tools.py:322)
   │         └─ run_command → shell.py: approve? timeout 120s
   │              → saída > 2000 chars vai para .mini-harness/toolout/
   │              → comando repetido devolve só o delta (tools.py:297)
   │         ▼
   │      resultado idêntico a um já visto (sha1)?  → 🔒 "Resultado idêntico…"  turn.py:465
   │      (a ferramenta JÁ executa; só o texto é trocado pelo aviso)
   │         ▼
   │      messages += {role: tool, content: clip(max_tool_chars=16.000)}  turn.py:518
```

---

## 5. Contexto, cobertura e reciclagem

```
ESTADO                         ONDE VIVE                    LIMITE
────────────────────────────────────────────────────────────────────────
system prompt + contexto       messages[0]                  reset a cada turno
histórico do chat (serviço)    SessionStore (JSON)          full em disco
o que o modelo vê do histórico job["history"]               history_limit=40
                                                             (slide_in_blocks, bloco=10,
                                                              drop_leading_non_user)
memória dos agentes (equipe)   agent_histories              MAX_AGENT_HISTORY=40
mensagens do turno             messages[1:]                 cresce
resultado de ferramenta        messages[k].content          clip 16.000 chars
resultados antigos             viram stub                   tool_keep_full=4
                                                             + bloco (corte em blocos)
pins por arquivo               não viram stub               TOOL_PIN_FILES=6,
                                                             TOOL_PIN_FILE_CHARS=240k,
                                                             share 0,6 do orçamento
orçamento do turno             soma de content              context_budget=600.000
cache de resultados            Agent._result_cache          64 entradas / 8MB
arquivo em estudo (memória)    _materialized_files          STUDIED_FILE_MAX=3
cobertura (histórico)          read_coverage (turno)        —
cobertura (visível)            _visible_read_state()        recalculada das mensagens
versão do arquivo              file_version()               invalida cobertura e cache
```

Ponto importante: **o corte do histórico no serviço apaga os `role: tool`**
(`team.trim_history`, usado em `service/runner.py:337`). O modelo fica com o
*texto* dos turnos anteriores (suas promessas, "vou ler X") e sem o *conteúdo*
que já leu → relê.

---

## 6. Pontos de travamento (id, onde, sintoma, saída)

### A. Processo / rede

| # | Ponto | Onde | Sintoma | Saída |
|---|---|---|---|---|
| A1 | Cliente espera sem prazo | `client_api.py:107-140` (`request_timeout=0`) | chat "parado" (turno rodando) | `Ctrl+C` → `/cancel`; `/status` |
| A2 | Serviço espera o worker | `manager_common.py:241`, `server.py:456` | HTTP 504 | `HARNESS_TURN_TIMEOUT`; worker morto → 503 |
| A3 | Pool sem slot livre | `pool.py:67-83` | `WorkerTimeout: nenhum worker livre` | `--workers N` |
| A4 | Worker = 1 job por vez | `worker.py:104` | um turno lento tranca os outros | `--workers N` |
| A5 | Hot reload espera ocioso | `service.py` `on_change → reload_when_idle(max_wait=300)` | "hot reload adiado: turno longo em andamento" | esperar o turno; `/reload wait` |
| A6 | Turno falho não entra no histórico | `server.py:476` (HTTP 502) | resposta perdida; chat mostra ERRO | ✅ corrigido: grava user+assistant (com `[turno não concluído: …]`) antes do 502 |
| A7 | LLM lento/mudo | `llm.py` (timeout 120, retries 2) | STOP_LLM_ERROR → 502 | `HARNESS_TIMEOUT` / `HARNESS_MAX_RETRIES` |

### B. Laço do turno

| # | Ponto | Onde | Sintoma | Saída |
|---|---|---|---|---|
| B1 | Modelo devolve vazio | `turn.py:276` → `STOP_COMPLETED` | `(resposta vazia) [turno terminou como <motivo>]` | ✅ corrigido: `client_repl.py` imprime o `stopped_reason` |
| B1b | Resposta CORTADA no teto de tokens | `llm.py` não lia `finish_reason`; `turn.py` fechava como `STOP_COMPLETED` | `(resposta vazia)` + HTTP 200 + nada executado, sem erro nenhum | ✅ corrigido: `llm.extract_finish_reason` → `STOP_LLM_TRUNCATED` (length) ou `STOP_EMPTY_REPLY`, com texto explicando e `HARNESS_MAX_TOKENS` |
| B2 | Trava de repetição | `turn.py:350` (chave ∈ `seen_calls`) | ferramenta não executa; volta "repetido" | variar argumentos; se insistir → B4 |
| B3 | Revivência 2× do cache | `turn.py:368` | "Você já releu…" | idem |
| B4 | Estagnação | `turn.py:553` | 🛑 STOP_STAGNATED | ✅ corrigido: `HARNESS_STAGNATION_LIMIT` (0 desliga; padrão 10) |
| B5 | Maratona de leitura | `turn.py:551/566` | 🛑 STOP_READ_MARATHON | `HARNESS_READ_MARATHON_LIMIT` (0 desliga) ✅ feito |
| B6 | batch só com leituras bloqueadas | `turn.py:442` (`batch_all_reads_blocked`) | volta sem novidade → alimenta B4/B5 | mudar faixa/arquivo |
| B7 | Comando negado / timeout | `shell.py:203`, `shell.py:240-251` | comando não roda (texto de negativa) | `/auto on`, `/danger on` |
| B8 | max_turns / turn_ceiling / tokens / chamadas | `turn.py` (default OFF) | 🛑 só se configurado | `HARNESS_MAX_TURNS`, `HARNESS_MAX_TURN_TOKENS`, `HARNESS_MAX_MODEL_CALLS` |

### C. Contexto e cobertura

| # | Ponto | Onde | Sintoma | Saída |
|---|---|---|---|---|
| C1 | LEITURA BLOQUEADA | `read_policy.py:69-95`, `166-179` | 🔒 texto de bloqueio | outro offset/arquivo, ou editar o arquivo |
| C2 | Stub convidava a repetir | `context.py:374` | no turno seguinte apontava para algo que já saiu do prompt | ✅ corrigido: o stub agora diz "não repita a mesma chamada" |
| C3 | Orçamento aperta os pins | `context.py:414` + `_compact(..., pinar=False)` em `context.py:463` | perde o arquivo em estudo | `HARNESS_CONTEXT_BUDGET` maior |
| C4 | `drop_evicted` nunca é chamado | `context.py:23` (definido, zero usos) | código morto (a cobertura visível é recalculada) | remover ou usar |
| C5 | Histórico cortado apaga tools | `server.py:26` + `history.py` + `runner.py:337` | relê o que já leu | sessão nova, `/clear`, `/new` |
| C6 | materialize só em `.py` ≥2k | `agent/inspection.py` (`STUDIED_FILE_*`) | arquivo grande de outro tipo não é injetado | — |

---

## 7. Onde caem os seus dois arquivos

**`erro.txt`** (transcript do chat, 4 turnos) — turnos com 15, 11, 6 e 5 voltas,
todas **abaixo** de 16 → **não** foi o freio de maratona (B5). Duas respostas
vazias → **B1**. `contexto inicial 0 chars` → `build_context` não achou nada
nas mensagens "o q eu havia pedido…" e "sim". `Linhas já entregues
anteriormente foram omitidas (faixas …)` → **C1 na forma parcial** (filtro de
sobreposição). Custo: 611k tokens no 1º turno (prompt 593k, cache 67%).

**`erro1.txt`** — `Você > oi, tudo bem` → 9 voltas, 23 execuções, 22 leituras,
4344 linhas pedidas / 1115 sobrepostas (25,7%), `contexto inicial 0 chars`.
É **C5**: o serviço manda só os textos (user/assistant); o modelo retoma a
promessa pendente do turno anterior ("Primeiro leio os pontos de integração…")
e relê do zero. Nada de B5 aqui também.

**A causa do "(resposta vazia)" está no log**, não no transcript —
`.mini-harness/logs/agent.log`:

```
15:41:47 | turno ok em 25.6s | llm_calls=1 prompt=7395  completion_tokens=8000   ("escreva sometne um arquivo")
15:42:38 | turno ok em 28.2s | llm_calls=1 prompt=6712  completion_tokens=8000   ("esta com erro e nao tem de…")
15:44:04 | turno ok em 29.5s | llm_calls=1 prompt=6782  completion_tokens=8000   ("sim")
15:45:46 | turno ok em 28.1s | llm_calls=1 prompt=9264  completion_tokens=8000
14 de 97 turnos "ok" terminaram com completion_tokens == 8000 == HARNESS_MAX_TOKENS
```

`completion_tokens` exatamente igual a `max_tokens` (8000) = **resposta cortada
pelo teto** (`finish_reason=length`). O `finish_reason` não era lido por ninguém
(só o legado `mini_code.py:484`), então a volta sem texto caía em
`STOP_COMPLETED` → `ok=True` → HTTP 200 → `reply=""` → `(resposta vazia)`.
Nenhum erro aparecia porque, para o harness, **não havia erro**.

**Correção (padrão novo: `HARNESS_MAX_TOKENS=0` = sem limite).** `max_tokens`
só vai no pedido quando é > 0; a mensagem sem texto/sem tool call agora vira
`STOP_EMPTY_REPLY` (ou `STOP_LLM_TRUNCATED` se `finish_reason=length`) com o
que o provedor mandou (`finish_reason`, `completion_tokens`, `reasoning_chars`,
`model`) — e o `llm.py` grava `RESPOSTA VAZIA do provedor: {...}` no log.
Sonda ao vivo com a chave do `.env`: `sem teto (0) → content='OK' |
finish_reason='stop' | completion_tokens=22`.

---

## 7.1 Outline primeiro (mudança de arquitetura)

Antes: o pré-carregamento ia direto ao **corpo** dos símbolos ranqueados
(`read_symbol_context(depth=1)` em `retrieval.py`; até 8 em `astplan.plan_inspection`)
— 1 a 3 corpos consumiam o orçamento de 6.000 chars e os outros candidatos
sumiam.

Agora (`HARNESS_CONTEXT_OUTLINE=true`, padrão):

```
build_context / plan_inspection
   ├─ 1) OUTLINE   astplan.outline_block(): `arquivo:linhas kind assinatura — doc`
   │      até MAX_OUTLINE_SYMBOLS=20 candidatos, fatia OUTLINE_SHARE=0.34 do orçamento
   └─ 2) CÓDIGO    só os MAX_BODY_SYMBOLS=2 melhores, com depth=0 (sem deps)
                   e "USADO POR" apenas do 1º
```

`Symbol.header()` continua sendo a linha do outline; `InspectionPlan.symbols`
(usado como `skip`) segue significando **código entregue** — nome no outline não
conta como lido. `plan_named_files` (arquivo `.py` citado pelo nome) não mudou:
continua lendo o arquivo inteiro.

Medido no projeto real (`probe_outline2.py`, teto 6.000):

| consulta | antes (só código) | agora (outline+corpo) |
|---|---|---|
| "compactacao de resultados de ferramenta" | 1.078 chars, 0 nomes, 1 corpo | 1.346 chars, 1 nome, 1 corpo |
| "freios de maratona e estagnacao" | 3.983 chars, fallback = lista de nomes | igual (não há casamento lexical) |
| "ContextPlanner em harness/mini_harness/retrieval.py" | 2.971 chars, 6 nomes, 2 corpos | 4.234 chars, 25 nomes, 1 corpo |

Custo: +~270 a +1.260 chars no caso com casamento. Ganho: 20 candidatos
visíveis em vez de 2–3 — o modelo escolhe com `read_symbol(nome)` em vez de
receber o palpite inteiro. `HARNESS_CONTEXT_OUTLINE=false` reverte.

## 8. O que NÃO existe (lacuna, não bug)

- Nenhuma ferramenta de internet: sem `web_fetch`, sem `web_search`, sem
  extrator de HTML/JS. grep: 0 ocorrências em `tool_specs.py` / `tools.py`;
  `web.py` / `websearch.py` não existem.
- Consequência: tarefa que depende de fonte externa só pode virar leitura
  local → cai em B5/C5.
