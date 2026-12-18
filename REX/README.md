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
| `rex-service` | ponte da UI: turno, stream de eventos, cancelar | (o `client_api.py`/`server` Python) |
| `apps/rex-desktop` | casca Tauri fina (fora do workspace) | — |

## Casca grafica (Tauri)

O app vive em `apps/rex-desktop` e e **fino de proposito**: nao tem logica. Ele so
converte comando da janela em chamada ao `rex-service` e transforma `TurnEvent` em
evento para o frontend (`apps/ui`).

```powershell
cd C:\Users\Vaio\Downloads\MINI-HARNESS\REX\apps\rex-desktop
cargo test --lib        # 2 testes da ponte, sem abrir janela
cargo check             # valida a casca
cargo tauri dev         # abre a janela (precisa de WebView2 no Windows)
cargo tauri build       # gera instalador (macOS: .app/.dmg; Windows: .msi/.exe)
```

### Empacotamento reproduzivel

```powershell
cd C:\Users\Vaio\Downloads\MINI-HARNESS\REX
.\scripts\package.ps1            # confere versao/icones e compila a CLI (sempre)
.\scripts\package.ps1 -Bundle    # + instalador do Tauri (msi/nsis no Windows, dmg no macOS)
.\scripts\package.ps1 -Target x86_64-apple-darwin -Bundle   # cross-compile
```

A versao e unica (`Cargo.toml` do workspace); `tauri.conf.json` repete e o teste
`crates/rex-cli/tests/version_contract.rs` falha se divergir. Icones saem de
`apps/rex-desktop/icons/make-icons.ps1` (PNG, ICO e ICNS montados a mao).
Metadados por SO: `tauri.windows.conf.json` (NSIS currentUser) e
`tauri.macos.conf.json` (`minimumSystemVersion` 10.15).

Comandos expostos a janela (`src/lib.rs`):

| Comando | Devolve |
|---|---|
| `info` | versao, workspace, modelo, `web_enabled`, `turn_ceiling` |
| `index_status` | arquivos / fontes / simbolos do workspace |
| `run_turn(query)` | `TurnReport` (resposta, `stop`, metricas) + stream `turn-event` |
| `cancel_turn` | `true` se havia turno em andamento |

Eventos (`TurnEvent`, serializados com `kind` em snake_case): `anticipated`,
`round_started`, `tool_called`, `tool_done`, `compacted`, `stopped`.

Cancelamento: o botao "parar" liga a bandeira `cancel`; o loop do turno a le no topo
da volta seguinte e encerra com `StopReason::Cancelled` (sem esperar o modelo).

Fora do workspace (`[workspace]` proprio no `Cargo.toml` do app) de proposito: assim
`cargo test --workspace` na raiz nunca baixa o stack grafico. Os icones sao gerados por
`apps/rex-desktop/icons/make-icons.ps1` (PNG + ICO montado a mao, sem dependencia).

## Documentos

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — invariantes, portas, fluxo, extensão
- [`DECISIONS.md`](DECISIONS.md) — ADRs com os erros e acertos herdados do harness Python
- [`PLAN.md`](PLAN.md) — fases F0..F6 com critérios de aceite
