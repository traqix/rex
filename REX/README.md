# REX — chassi de *harness code* em Rust + Tauri

REX é a reescrita do `mini_harness` (Python) como **chassi**: um núcleo determinístico que
antecipa leitura, indexa o projeto, limpa web e mede orçamento, com o LLM apenas decidindo
o próximo passo. Rust no núcleo (portátil macOS/Linux/Windows, um binário só) e Tauri na
casca gráfica.

```
pedido ──► ANTECIPAÇÃO (determinística, sem LLM)
           ├─ index      : símbolos + outline + busca léxica
           ├─ readplan   : faixas dos arquivos citados  ──► cobertura
           └─ webplan    : URL citada → fetch → limpeza ──► cobertura
                          │
                          ▼  injetado em messages[0] (imune a compactação)
                     ┌──────────┐
              volta │   LLM    │  decide tool calls
                     └────┬─────┘
                          ▼
                  POLÍTICA DE LEITURA  (gate por cobertura: LEITURA BLOQUEADA)
                          ▼
                  REGISTRY DE TOOLS  (batch, read, write, shell, web_fetch)
                          ▼
                  ORÇAMENTO (compactação + tetos) ──► próxima volta ou STOP
```

## Compilar e testar

```powershell
cd C:\Users\Vaio\Downloads\MINI-HARNESS\REX
cargo test --workspace            # 0 rede: portas são mockadas
cargo run -p rex-cli -- selftest  # roda o chassi inteiro offline
cargo run -p rex-cli -- index --root <pasta> --outline
cargo run -p rex-cli -- web https://exemplo.com --max-chars 4000
cargo run -p rex-cli -- plan "leia crates/rex-core/src/config.rs e explique"
```

## Mapa de crates

| Crate | Papel | Espelha no Python |
|---|---|---|
| `rex-core` | config, erros, mensagens, **portas** (traits) | `config.py`, `llm.py` (tipos) |
| `rex-budget` | orçamento do turno, compactação, stops | `agent/constants.py`, `agent/context.py` |
| `rex-readstate` | cobertura de leitura, gate, chaves `file:`/`web:` | `agent/readstate.py`, `agent/read_policy.py` |
| `rex-index` | símbolos, outline, busca léxica, ContextPlanner | `codeindex/`, `retrieval.py`, `astplan.py` |
| `rex-web` | SSRF, charset, extrator HTML, blocos, webplan | `webpage*.py`, `webplan.py`, `webcoverage.py` |
| `rex-tools` | specs, registry, tools, spill de saída | `tool_specs.py`, `tools.py`, `shell.py` |
| `rex-agent` | antecipação + loop do turno + métricas | `agent/turn.py`, `agent/inspection.py` |
| `rex-llm` | cliente OpenAI-compatível + retry 429 | `llm.py` |
| `rex-cli` | binário `rex` | `cli.py` |
| `apps/rex-desktop` | casca Tauri (fora do workspace) | — |

## Documentos

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — invariantes, portas, fluxo, extensão
- [`DECISIONS.md`](DECISIONS.md) — ADRs com os erros e acertos herdados do harness Python
- [`PLAN.md`](PLAN.md) — fases F0..F6 com critérios de aceite
