# Plano: memória, aquisição e seleção de contexto no REX

Estudo comparativo `MINI-HARNESS` (Python, referência) × `REX` (Rust) + plano de fases.
Nada aqui foi implementado ainda — é o mapa para as ADRs seguintes (044+).

Legenda de evidência: `caminho:linha` no código-fonte, verificado nesta rodada.

---

## 1. O que o harness Python faz (a referência)

| Mecanismo | Onde | O que resolve |
|---|---|---|
| `ContextPlanner.prepare` com ranking de **símbolos** | `harness/mini_harness/retrieval.py:111` | escolhe candidatos por score, não por ordem de arquivo |
| **Outline primeiro**, corpo só dos melhores (`OUTLINE_SHARE`, `MAX_OUTLINE_SYMBOLS`, `MAX_BODY_SYMBOLS`, `astplan.outline_block`) | `retrieval.py:128-143`, `astplan.py` | nome custa ~1/15 de um corpo; o modelo escolhe o que abrir |
| `skip` do que já foi entregue | `agent/inspection.py:124-133` | zero duplicação entre blocos |
| **Arquivo citado** lido pelo próprio harness (numerado + mapa do que falta) | `astplan.plan_named_files`, `inspection.py:97-119` | prompt recebia 0/481 linhas antes; 26 voltas viraram 1 |
| Plano estrutural sempre que o pedido é inspeção | `inspection.py:12-17` | um símbolo achado no lexical não desliga o índice |
| **Cobertura sincera** das faixas entregues | `inspection.py:55-77` | reler o que já está no prompt é barrado antes da volta |
| **Arquivo em estudo sob demanda** (2+ leituras / 25% do arquivo → injeta inteiro em `messages[0]` e estiga os resultados) | `inspection.py:214-266` | fim do ciclo "24 leituras do mesmo arquivo" |
| **Pins por arquivo** na compactação (por linhas entregues, não por recência; `TOOL_PIN_*`) | `agent/context.py:_pinned_tool_results` | arquivo em estudo não perde a janela quando o modelo abre 3 outros |
| **Estigar argumentos volumosos** (`ARG_STUB_THRESHOLD`, `OMITTED_ARGS`) | `agent/context.py:_stub_old_arguments` | `write_file`/`batch` reenviados inteiros a cada volta |
| **Compactação em bloco** (gatilho `keep + bloco`), prefixo estável | `context.py:_enforce_context` | cache de prompt do provedor continua batendo |
| **Cache de resultado com versão de arquivo** (`_result_cache`, `file_version`) e restauração do estigado | `context.py:_result_source_versions/_cache_result` | repetir chamada depois da compactação não volta ao disco |
| Contagem de contexto **excluindo stubs e histórico** | `context.py:_context_chars` | orçamento consumido pelo registro do que se perdeu |
| Bloco de contexto nunca é compactado (vai em `messages[0]`) | `inspection.py:29-32` | código entregue não evapora |

---

## 2. O que o REX tem hoje (o bom)

- Compactação **ancorada no índice** (ADR-021/036/039): o stub carrega `nome(args)` + linhas-âncora + `estrutura: arquivo linhas a-b/total · função x (12-30) chama, usado por` — isto é **melhor** que o harness, manter.
- Releitura pós-compactação ampliada até o símbolo inteiro (ADR-037/038/040/041), inclusive dentro de `batch` e `read_files`, com `depends_on` seletivo (ADR-042).
- Índice incremental + AST real (Rust/Python/JS/TS/Go/Java) + `RefGraph` + impacto (ADR-018/020/022/023/032/033).
- Gate de cobertura (`rex-readstate`) e sessão append-only (ADR-024).

---

## 3. Diagnóstico: por que "é burro e não guarda nada"

### 3.1 Aquisição (o que entra no prompt antes do LLM) — fraca

1. **`lexical_hits` é um grep sem rank** (`crates/rex-index/src/planner.rs`, fn `lexical_hits`):
   percorre `index.files` na ordem em que o índice varreu, `read_to_string` de **cada arquivo**,
   devolve as 12 primeiras linhas que casam com qualquer termo. Sem score, sem limite de
   bytes varridos, sem `search_time_ms` — e o resultado depende da ordem do sistema de arquivos.
   O harness tem `MAX_SEARCH_BYTES`, `MAX_SEARCH_SECONDS`, `search_truncated`.
2. **Sem ranking de símbolos.** `index.find_symbols(term, 6)` casa por *nome* e o
   `hit_block` corta em 24 linhas. Um termo genérico ("contexto", "cache") enche o bloco com
   os 6 primeiros símbolos alfabéticos. O harness pontua (`astrank`).
3. **Orçamento único e truncando o fim** (`planner.rs`, `truncate_chars(&out, budget)`
   com `context_chars = 6000`, `config.rs:77`): mapa → outline → símbolos → impacto →
   lexical. Quando estoura, **o bloco lexical (o mais valioso) é o que morre**. Sem reserva
   por bloco (o harness tem `OUTLINE_SHARE`).
4. **Nada de aquisição durante o turno.** `anticipate` roda uma vez, no topo
   (`crates/rex-agent/src/turn.rs:211-231`). Não existe o equivalente a
   `materialize_studied_files`: se o modelo ler 5 faixas do mesmo arquivo, o chassi não
   percebe, não injeta o arquivo inteiro em `messages[0]` e continua pagando voltas.
5. **Sem `skip`.** `Anticipation`/`ContextPlan` não recebem o que já foi entregue.
6. **Knobs mortos:** `config.prefetch_lines` (`config.rs:32,79`) e
   `config.context_budget` (`config.rs:16,71`) **não são lidos em lugar nenhum** do
   workspace (busca confirmada). Ou seja: `prefetch` não existe e o **teto de contexto do
   turno não existe** — nada impede o prompt de crescer até o limite do modelo.

### 3.2 Memória (entre turnos) — quase inexistente

7. **`Agent.history` não sobrevive ao turno** na prática: `TurnService` cria
   `Agent::new(...)` a cada turno (`crates/rex-service/src/service.rs:329`) e a CLI `rex turn`
   é um processo novo por pedido (`crates/rex-cli/src/main.rs:463`). `remember()`
   (`turn.rs:195`) só serve dentro da mesma instância (multi-agente, ADR-027).
8. **A única memória é `resume_text`**: `session_resume_turns = 3`,
   `session_resume_chars = 1_200` (`config.rs:94-95`) e o resumo é só
   pedido/resposta/parada/voltas/tokens/arquivos (`crates/rex-session/src/lib.rs:382-422`).
   **Não guarda:** trechos de código já lidos, decisões, fatos do projeto, símbolos
   descobertos, hipóteses descartadas, próximo passo. 1.200 chars ≈ 300 tokens.
9. **Não existe memória durável de projeto** (`.rex/memory.*`): nada de "o módulo X
   depende de Y", "o teste do pacote é `cargo test -p Z`", "este arquivo é o entrypoint".
   Tudo é redescoberto (e re-pago) a cada turno.

### 3.3 Seleção / compactação — corte por ordem, sem retenção

10. **`compact_history_with` estiga do início, sem pino por arquivo**
    (`crates/rex-budget/src/compaction.rs:82-119`). O harness pina por **linhas
    entregues no turno** (`_pinned_tool_results`): em REX, abrir 3 arquivos novos
    empurra o arquivo em estudo para fora da janela, `live_coverage` recalcula
    (`turn.rs:341`), a cobertura cai e a releitura fica liberada — o loop de releitura
    que o harness resolveu.
11. **Argumentos de `tool_calls` nunca são encolhidos.** `write_file`/`edit_file`/`batch`
    carregam o conteúdo inteiro do arquivo no `assistant.tool_calls[].args` e ele é
    reenviado em **toda** volta até o fim do turno (`openrouter.rs:64-81` serializa
    `c.args.to_string()`). O harness troca por `OMITTED_ARGS` acima de
    `ARG_STUB_THRESHOLD`. Custo real: um `write_file` de 20 KB × 20 voltas = 400 KB de prompt.
12. **A volta atual não é protegida:** `run_loop` chama a compactação antes de cada
    chamada (`turn.rs:315-331`) sem `proteger_desde`. Com `keep_full=8` e vários
    resultados por volta, o resultado que o modelo acabou de receber pode virar stub na
    volta seguinte (o harness blinda `proteger_desde`).

### 3.4 Cache — "os cache hits estão um lixo"

13. **Nenhuma noção de cache de prompt do provedor.** `OpenRouterClient::payload`
    (`crates/rex-llm/src/openrouter.rs:53-113`) manda só `model`/`messages`/`tools`/
    `max_tokens` — sem `cache_control` (dialeto Anthropic/OpenRouter) nem prefixo estável.
    E o prefixo **é instável por construção**: `messages[0]` é remontado a cada turno com
    `resume` + `antecipação` + `extra_prompt` (`turn.rs:233-256`), e a antecipação muda a
    cada pedido. Nada do turno anterior é reaproveitável.
14. **Não há métrica de cache hit.** `parse_response` lê só `prompt_tokens` /
    `completion_tokens` (`openrouter.rs:174-184`); `usage.prompt_tokens_details.cached_tokens`
    é ignorado. Impossível saber se está batendo ou não — e o painel/`Metrics` não tem campo.
15. **`ToolCache` é pobre** (`crates/rex-tools/src/cache.rs`):
    - `MAX_ENTRIES = 64` e, ao encher, `entries.clear()` (:84-86) — descarta **tudo**,
      inclusive o que acabou de ser usado; sem LRU.
    - **Qualquer ação limpa o cache inteiro** (`turn.rs:403-406`): um `write_file` em um
      arquivo invalida o cache de leitura dos outros 63.
    - **Vive um turno só** (`let mut cache = ToolCache::new()` em `turn.rs:272`): no turno
      seguinte a mesma leitura volta ao disco.
    - **Sem versão de arquivo.** O harness guarda `(mtime, size)` por arquivo e só reusa
      se a versão confere (`_result_source_versions`); aqui a invalidação é grosseira
      porque não há granularidade.
    - Resultado `!novelty` não entra (:81): uma chamada que já é repetida nunca é
      cacheada — justamente o caso em que o cache serviria.
    - Inclui `web_fetch` sem TTL nem checagem de `max_chars` (o comentário do módulo
      diz que existe, o código não tem `max_chars` na chave — ver §"a confirmar").

---

## 4. Plano de fases (proposto)

Ordem por impacto/custo. Cada fase fecha com teste e ADR, no padrão do repositório.

### F8.1 — Métrica de cache hit do provedor (base para tudo)
- `Usage` ganha `cached_tokens` (ler `usage.prompt_tokens_details.cached_tokens`,
  e `prompt_cache_hit_tokens` em provedor alternativo); `BudgetMeter` acumula;
  `Metrics.prompt_cache_hits`; linha "cache" no painel (`apps/ui`) e no `rex turn`.
- **Critério:** teste unitário com JSON de resposta contendo `cached_tokens=120` →
  `Metrics` mostra 120; teste e2e (ScriptedLlm) garantindo o campo no relatório.

### F8.2 — `ToolCache` com política e invalidação fina
- LRU de verdade (evicta a entrada mais antiga usada, não `clear()`), chave com
  `max_chars` do `web_fetch`.
- Cache **entre turnos** (`Arc<Mutex<ToolCache>>` no `TurnService`), com
  **versão por arquivo** (`(mtime_ms, size)` do `IndexHandle`, que já tem os metadados):
  - leitura invalida só quando o arquivo-fonte mudou;
  - ação (`write_file`/`edit_file`/`run_command`) invalida só as entradas que tocam
    o arquivo alvo — ou tudo quando `run_command` (não se sabe o que mudou);
- `!novelty` passa a ser cacheado quando o resultado é puro (o hit continua devolvendo
  `novelty=false`).
- **Critério:** 6 unit em `rex-tools::cache` (LRU, versão, escopo de invalidação) +
  3 e2e: editar `a.rs` não invalida leitura de `b.rs`; contar `tool_cache_hits` em
  turno 2 com disco igual.

### F8.3 — Estigar argumentos volumosos + `proteger_desde`
- `compact_history_with` ganha dois passos: (a) troca `tool_calls[].args` por marcador
  acima de `ARG_STUB_THRESHOLD` nas chamadas fora da janela; (b) recebe `proteger_desde`
  (índice da 1ª mensagem da volta) e nunca estiga o que o modelo ainda não viu.
- Métrica `stub_args_chars` (quanto deixou de ser reenviado).
- **Critério:** 2 unit em `rex-budget` + 2 e2e: `write_file` de 30 KB em `messages`
  antigo vira marcador; resultado da volta atual fica intacto.

### F8.4 — Pins por arquivo na compactação (mata o loop de releitura)
- Porta de `_pinned_tool_results`: ordena arquivos por **linhas entregues no turno**
  (não recência), reserva `TOOL_PIN_FILES`/`TOOL_PIN_FILE_RESULTS`/`TOOL_PIN_FILE_CHARS`
  como fração de `context_budget` (hoje morto — ver F8.5).
- **Critério:** e2e que reproduz o caso: ler 5 faixas de `x.rs`, abrir 3 outros arquivos,
  o resultado de `x.rs` sobrevive; `Metrics.compacted_pinned` > 0.

### F8.5 — `context_budget` passa a valer (teto real do turno)
- Ligar `config.context_budget` (600 000 hoje, ninguém lê): `_enforce` com duas réguas —
  quantidade (`keep+slack`, já existe) **e** orçamento em chars; ao estourar, aperta a
  janela (mantendo ≥1 resultado) e depois solta os pins.
- Bloquear o crescimento por `max_result_chars` também por volta (soma dos resultados).
- **Critério:** e2e com resultados gigantes: a soma do prompt do turno nunca passa de
  `context_budget`; `Metrics.context_chars_peak` registra o pico.

### F8.6 — Aquisição durante o turno ("arquivo em estudo")
- `Agent` observa as leituras da volta (`read_file`/`read_files`), conta faixas por
  arquivo e, ao cruzar (2+ leituras **e** ≥25% do arquivo — números do harness), lê o
  arquivo uma vez e **injeta em `messages[0]`** (imune à compactação), estigando os
  resultados antigos daquele arquivo e registrando a cobertura total.
- `Metrics.studied_files`.
- **Critério:** e2e: 3 `read_file` em subfaixas de um arquivo de 300 linhas →
  `messages[0]` contém o arquivo inteiro; ainda `reread_resolved` não cresce.

### F8.7 — Rank de verdade na antecipação (o `ContextPlanner` deixa de ser burro)
- **BM25/TF-IDF** sobre o índice (linhas e símbolos), com cache por geração do índice:
  substitui `lexical_hits` (grep na ordem do disco).
- **Rank de símbolos** por: match exato do nome > prefixo > contém > corpo/doc;
  peso por raridade (IDF), por serem `pub`, por aparecerem no `RefGraph` (quem usa).
- **Reserva de orçamento por bloco** (mapa/outline/símbolos/impacto/lexical) em vez de
  `truncate_chars` no fim; bloco lexical com reserva mínima garantida.
- **`skip`** dos símbolos já entregues.
- **Critério:** unit: query "onde o rate_limit é usado" devolve o símbolo certo primeiro
  e não é afetado pela ordem que os arquivos entram no índice; unit de orçamento:
  nenhum bloco pode consumir mais que sua fatia.

### F8.8 — Memória de projeto durável (`.rex/memory.md` / `.rex/memory.jsonl`)
- Dois níveis:
  1. **Fatos do projeto** (derivados do índice, determinísticos): entrypoints, comandos
     de teste por pacote (o `doctor` já descobre marcadores de build — ADR-034),
     módulos centrais pelo `RefGraph` (os mais referenciados), convenções detectadas.
     Regenerado quando a geração do índice muda.
  2. **Memória de sessão acumulada**: decisões, arquivos-chave, "o que já foi tentado
     e falhou", próximo passo. Escrito no fim do turno a partir do que o agente disse
     + dos arquivos tocados (já está no `.jsonl`).
- Entra no prompt como bloco próprio (`=== MEMORIA DO PROJETO ===`), com orçamento
  separado (`memory_chars`, novo) — e **fora** do bloco que muda a cada pedido,
  para o prefixo do cache ficar estável (ordem: sistema fixo → memória → antecipação
  volátil por último).
- **Critério:** e2e: turno 2 sem `--session` ainda sabe o comando de teste e os módulos
  centrais; `Metrics.memory_chars`.

### F8.9 — Cache de prompt do provedor (o "cache hits" de verdade)
- **Ordem estável do prompt**: `messages[0]` = parte imutável (regras + memória do
  projeto) e a antecipação volátil **em mensagem própria depois** — hoje tudo é
  concatenado em `messages[0]` (`turn.rs:248-256`), então qualquer mudança de pedido
  invalida o prefixo inteiro.
- Marcar o ponto de corte do cache no dialeto do provedor (Anthropic-style
  `cache_control: {type: ephemeral}` em blocos / ou o automático do OpenAI com prefixo
  estável) — **validar antes** com `web_fetch` na doc do OpenRouter; sem suporte,
  manter só a ordem estável (já ajuda provedores com cache automático).
- `LlmRequest` ganha `cache_prefix_hint: Option<usize>` (quantas mensagens são estáveis).
- **Critério:** unit no `payload`: dois pedidos com o mesmo prefixo estável produzem
  bytes idênticos nos primeiros N blocos; `Metrics.prompt_cache_hits` (F8.1) medido
  em 2 turnos seguidos.

---

## 5. Ordem sugerida e o que medir

Sugestão de execução: **F8.1 → F8.3 → F8.5 → F8.2 → F8.4 → F8.6 → F8.7 → F8.8 → F8.9**
(métrica primeiro, depois o que é barato e corta custo agora, depois aquisição/inteligência,
cache de prompt por último porque depende da ordem estável de F8.8).

Métricas a colocar no painel/`Metrics` desde já (todas derivadas das fases):
`prompt_cache_hits` (tokens), `tool_cache_hits`, `stub_args_chars` (economia),
`context_chars_peak`, `compacted_pinned`, `studied_files`, `memory_chars`.

## 6. Riscos

| Risco | Mitigação |
|---|---|
| Cache entre turnos servir dado velho | chave = `(mtime_ms, size)` do índice; `run_command` invalida tudo |
| Injetar arquivo em `messages[0]` estourar o prompt | teto `STUDIED_FILE_MAX_CHARS` + reserva de orçamento (F8.5) |
| Rank lexical errar em projeto grande | limitar bytes/tempo (`MAX_SEARCH_BYTES`/`MAX_SEARCH_SECONDS` do harness) e degradar para o plano atual |
| Ordem do prompt quebrar testtes de contrato (`messages[0]` hoje tem tudo) | ADR + ajustar e2e que leem `messages[0]` |
| Memória do projeto virar lixo | memória derivada é regenerada do índice; a de sessão é append-only com orçamento |

## 7. A confirmar antes de mexer

- ~~`web_fetch` na doc do OpenRouter: suporte a `cache_control` / caching automático e o
  nome exato do campo de tokens cacheados na resposta.~~ **RESOLVIDO (ADR-052)**: a doc
  confirma `cache_control: {type: "ephemeral"}` em blocos de conteúdo; o provedor traduz
  para `prompt_cache_breakpoint` nos modelos que exigem. O campo de tokens cacheados é
  `usage.prompt_tokens_details.cached_tokens` (dialeto OpenAI/OpenRouter) e
  `usage.prompt_cache_hit_tokens` (compatíveis) — `openrouter.rs::cached_tokens_of`.
- ~~`rex_tools::cache` diz (comentário, :5-6) que o cache cobre `web_fetch` cortado por
  `max_chars`, mas a chave (`cache::key`, :48-51) só tem nome+args — um `web_fetch` com
  `max_chars` diferente é uma chave diferente. Verificar se o comentário ou o código certo.~~
  **RESOLVIDO (ADR-046)**: o código é que estava certo — `max_chars` faz parte dos
  argumentos, logo já entrava na chave canônica; o teste
  `max_chars_do_web_fetch_entra_na_chave` agora prova isso.

## 8. Estado da execução

**Nove fases implementadas, 481 testes verdes (49 suítes, 0 falhas).**

| Fase | ADR | O que mudou | Onde |
|---|---|---|---|
| F8.1 | 044 | `Usage.cached_tokens` + `Metrics.prompt_cache_hits`; parse dos três dialetos; clamp `<= prompt_tokens` | `rex-core/ports.rs`, `rex-llm/openrouter.rs`, `rex-budget/meter.rs`, UI |
| F8.2 | 046 | `ToolCache`: LRU (não `clear()`), versão `(mtime,size)` por arquivo, invalidação fina por escopo, **atravessa turnos** | `rex-tools/cache.rs`, `rex-service/service.rs`, `rex-agent/turn.rs` |
| F8.3 | 045 | argumentos volumosos → marcador; `proteger_desde` (a volta em curso nunca é estigada) | `rex-budget/compaction.rs` |
| F8.4 | 047 | pins por arquivo (recência + linhas entregues), **dentro** da cota `keep_full` | `rex-budget/compaction.rs` |
| F8.5 | 048 | `context_budget` passou a valer: segunda régua por chars, solta pins quando estoura | `rex-budget/compaction.rs`, `rex-agent/turn.rs` |
| F8.6 | 049 | arquivo em estudo: 2+ leituras **com linhas novas** e 25% → injeta inteiro em `messages[0]` | `rex-agent/study.rs` |
| F8.7 | 050 | rank de verdade (score + fatias por bloco + reserva) e `prefetch_lines` deixou de ser knob morto | `rex-index/rank.rs`, `rex-index/planner.rs` |
| F8.8 | 051 | memória de projeto durável, derivada do índice (`.rex/memory.md`) | `rex-index/memory.rs` |
| F8.9 | 052 | prefixo estável (regras → memória → resume) + `cache_control` no payload | `rex-agent/turn.rs`, `rex-llm/openrouter.rs` |

Métricas novas observáveis no painel: `prompt_cache_hits`, `compacted_args`,
`pinned_results`, `budget_freed_chars`, `studied_files`, `studied_chars`, `memory_chars`.
