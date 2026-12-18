# Arquitetura do REX

## 1. Princípio central

> O harness faz o trabalho **caro de descobrir**; o LLM só escolhe a **próxima ação**.

Tudo o que é determinístico (indexar, procurar, ler faixas, baixar e limpar página, medir
custo) roda **antes** da chamada ao modelo, dentro de um orçamento explícito. O que sobra
para o LLM é decisão, não busca.

## 2. Invariantes (validáveis em código)

| # | Invariante | Onde |
|---|---|---|
| I1 | Antecipação entra em `messages[0]` (system) e sobrevive à compactação | `rex-agent::anticipate` |
| I2 | Toda leitura entregue é registrada em cobertura; reler o mesmo trecho devolve `LEITURA BLOQUEADA:` | `rex-readstate::policy` |
| I3 | Cobertura é reconstruída dos **grants vivos**; resultado compactado perde o grant | `rex-agent::loop` |
| I4 | Compactação só dispara acima de `tool_keep_full + compaction_slack` (default 8+8=16), alvo `tool_keep_full` | `rex-budget::compaction` |
| I5 | Tetos totalizados existem e são ativos por padrão (`turn_ceiling=30`) | `rex-budget::BudgetMeter` |
| I6 | Saída grande não entra no contexto: vai para `.rex/toolout/` e volta cabeça+cauda | `rex-tools::spill` |
| I7 | Nenhuma busca de rede sem `validate_url` (esquema, host privado, IP privado) | `rex-web::ssrf` |
| I8 | HTML bruto em `.rex/webfetch/<hash>.html`; ao LLM vai só texto limpo em blocos `§n` | `rex-tools::web` |
| I9 | Linux/macOS/Windows: só `std` + crates puros; zero shell-out obrigatório | `Cargo.toml` |
| I10 | Erro de ferramenta vira **texto** no histórico, nunca `panic`/exceção no loop | `rex-tools::registry` |

## 3. Portas (hexagonal)

O núcleo não conhece HTTP, processo nem relógio. Contratos em `rex-core::ports`:

```rust
pub trait LlmClient  { fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse>; }
pub trait ShellRunner { fn run(&self, cmd: &str, cwd: &Path, timeout_ms: u64) -> RexResult<ShellOutput>; }
pub trait Fetcher     { fn fetch(&self, req: &FetchRequest) -> RexResult<FetchResponse>; }
```

Implementações: `rex-llm::OpenRouterClient` (HTTP), `rex-tools::pshell::PersistentShell`
(padrão, ADR-017) e `rex-tools::StdShell` (um processo por comando, `REX_PERSISTENT_SHELL=off`),
`rex-web::UreqFetcher`. Quem escolhe é `rex_tools::default_shell(&cfg)` — CLI e casca usam ele.
Nos testes: `NoNetworkFetcher`, `ScriptedLlm`, `FakeShell` — a suíte roda **offline**.

## 4. Orçamento e compactação

```
trigger = tool_keep_full + compaction_slack      (8 + 8 = 16)
se resultados_vivos > trigger  →  estigma os mais antigos até sobrar tool_keep_full
```

Por que 16 e não 8: a compactação agressiva (trigger 8) apagava ~5 resultados de um mesmo
`batch`, derrubava a cobertura visível e a próxima ação previsível era **reler** — uma volta
inteira de prompt paga por resultado já comprado (loop caro).

Tetos (`StopReason`): `TurnCeiling` (total de voltas), `Stagnation` (voltas sem novidade),
`ReadMarathon` (voltas sem ação; 1 escrita zera), `MaxTurns`, `MaxModelCalls`.

## 5. Cobertura e gate de leitura

```rust
RangeSet            // faixas [a..b] mescladas por documento
Coverage            // key -> { total, ranges, fetches }
Grant { key, from, to, total }   // um grant = uma entrega viva no histórico
```

Chaves normalizadas: `file:<path>` (minúsculo, `/`, sem `./`), `web:<url>` (sem fragmento,
host minúsculo, `:80`/`:443` implícitos removidos).

Gate: `gate_read(&coverage, key, from, to)` → `Allow | Blocked(msg)`. Entrega **parcial** não
bloqueia (falta conteúdo melhor = pedido legítimo); só bloqueia o que já está integralmente
visível.

## 6. Pipeline web

```
webplan  →  extract_urls(query)  (máx 2)
         →  Fetcher::fetch (timeout 20s, teto 1MB, ssrf)
         →  charset (Content-Type → <meta> → BOM → utf-8 → latin1)
         →  extract  (remove script/style/noscript/svg/template, comentários;
                      nav/footer/aside = moldura: texto fora, links dentro)
         →  to_blocks (§1..§N)  →  select(max_chars, focus)
         →  messages[0]  +  grants de cobertura (1..=blocos_entregues)
```

Bruto salvo em `.rex/webfetch/<sha1_16>.html` (auditoria e depuração).
Kill switch: `REX_WEB=off` desliga antecipação e ferramenta.

## 7. Como estender (o "suporte a novas funções")

1. **Nova ferramenta**: implemente `rex_tools::Tool` (schema + call) e registre em
   `ToolRegistry::with_defaults()`. O prompt de sistema e o `batch` a herdam sozinhos.
2. **Nova antecipação**: um módulo em `rex-agent::anticipate` que devolva `Block { title, text, grants }`.
3. **Novo idioma/indexador**: implemente `rex_index::SymbolExtractor` e adicione ao `Index::build`.
4. **Nova camada de saída**: `rex-core::ports::LlmClient` (Anthropic, local, mock).

## 8. Tauri (casca portátil)

`apps/rex-desktop/src-tauri` expõe comandos finos sobre o `rex-agent`:
`rex_turn`, `rex_config`, `rex_index_status`, `rex_cancel`. Todo o trabalho pesado roda em
`std::thread` + canal de progresso (`tauri::Emitter`), nunca no thread de UI.
