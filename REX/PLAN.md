# Plano de construção do REX

Legenda: ✅ feito neste chassi · ⏳ fase seguinte

## F0 — Fundação ✅
- workspace, `rex-core` (config/erro/mensagem/portas), edição 2021, sem `unsafe`.
- Critério: `cargo test --workspace` verde sem rede.

## F1 — Orçamento ✅
- `BudgetMeter` com `TurnCeiling/Stagnation/ReadMarathon/MaxTurns`; compactação 8+8.
- Critério: teste provando que 17 resultados vivos → 8 vivos; e que o teto dispara.

## F2 — Leitura ✅
- `RangeSet`/`Coverage`/`Grant`, chaves `file:`/`web:`, `gate_read`.
- Critério: reler faixa coberta → `Blocked`; faixa não coberta → `Allow`.

## F3 — Índice ✅
- `Index::build` (varredura), `outline`, `search` léxico, `ContextPlanner` com orçamento.
- Critério: outline contém símbolos e respeita `outline_max_symbols`.

## F4 — Web ✅
- SSRF, charset, extrator, blocos `§`, `focus`, `webplan`, formatação para LLM.
- Critério: `<script>/<nav>/comentário` não saem no texto; SSRF bloqueia `127.0.0.1`.

## F5 — Ferramentas + loop ✅
- `ToolRegistry` (list_files, read_file, read_files, search_text, write_file, edit_file,
  run_command, web_fetch, batch), interceptor de leitura, antecipação, `TurnRunner`, métricas.
- Critério: `rex selftest` roda turno completo com `ScriptedLlm` e imprime métricas.

## F6 — Casca Tauri ⏳
- `apps/rex-desktop`: comandos `rex_turn`, `rex_index_status`, `rex_cancel`; progresso por evento.
- Critério: janela abre, turno roda em thread separada, UI mostra stream de progresso.

## F7 — Próximas fases ⏳
1. **actionplan** — antecipar *ação* (write/edit + comando de teste) e não só leitura.
2. **batch com dependência e paralelismo** (`depends_on`, fan-out para `web_fetch`/`run_command`).
3. **cache de tool por hash de argumento** (o campo `tool_cache_hits` já existe).
4. **shell persistente** (PowerShell/`sh` como processo de longa vida) + timeout por comando.
5. **indexação incremental** com `notify` (watch) e cache em disco (`.rex/index.bin`).
6. **AST real** por linguagem (syn para Rust, rustpython/ruff para Python) atrás de `SymbolExtractor`.
7. **histórico e sessões** em `.rex/sessions/<id>.jsonl` (retomada + auditoria).
8. **multi-agente** (`team`/`bus` do Python): handoff via mensagens tipadas.
9. **Tauri**: diff de arquivos, aprovação de comando destrutivo, tema claro/escuro.
10. **Empacotamento**: `cargo bundle`/`tauri build` para dmg (macOS), msi (Windows), appimage.

## Riscos e mitigação
| Risco | Mitigação |
|---|---|
| Compactação ainda gera releitura | métricas `read_lines_overlap`/`compacted_results` por turno |
| Rede lenta trava o turno | `web_timeout_ms` + teto de bytes + `WebDisabled` em teste |
| Extrator erra em páginas densas | bruto em `.rex/webfetch/`, filtro por `focus`, fallback opcional `trafilatura` |
| Crescimento do chassi | teto de 600 linhas por arquivo (regra herdada) e 1 responsabilidade por módulo |
