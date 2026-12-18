# REX · UI — estudo de contexto e plano de reconstrução

Documento de trabalho da reconstrução da janela (Tauri webview). Escrito a partir da
leitura do código, não de suposições: cada afirmação abaixo aponta o arquivo que a
sustenta.

## 1. O que o sistema é (o que a UI pode mostrar)

REX é um *chassi de harness code* em Rust. O modelo decide o próximo passo; o chassi
antecipa leitura, indexa por AST e mede orçamento.

- `crates/rex-agent/src/events.rs` — `TurnEvent`: **o único canal** entre o loop e a
  janela. Variantes: `anticipated`, `round_started`, `compacted`, `tool_called`,
  `tool_done`, `stopped`, `approval_requested`, `team_round`, `team_message`,
  `team_agent` (este último **envelopa** outro `TurnEvent` em `inner` — é assim que a
  UI sabe de qual agente é a linha).
- `crates/rex-service/src/service.rs` — `TurnService`: **um turno por vez**
  (`is_running`), `cancel()`, `respond_approval()`, `index_status()`, `sessions()`.
- `crates/rex-service/src/team.rs` — `TeamReport`: `task`, `rounds`, `stop`,
  `transcript`, `answers[{agent, answer, stop}]`, `roster`, `turns`, `model_calls`,
  `tool_calls`, `prompt_tokens`, `completion_tokens`, `session`, `events`.
- `crates/rex-service/src/doctor.rs` — `Doctor`: `checks[{group, name, value, level,
  hint}]`, `healthy`, `fails`, `warns`. `level` ∈ `ok|info|warn|fail`.
- `crates/rex-budget/.../meter.rs` — `Metrics` (o painel lê `rounds`, `model_calls`,
  `tool_calls`, `tool_blocked`, `tool_cache_hits`, `index_reused`, `index_parsed`,
  `anticipated_chars`, `prompt_tokens`, `completion_tokens`, `compacted_anchors`,
  `compacted_structural`, `reread_resolved`, `reread_extra_lines`).
- `StopReason` serializa em snake_case: `completed`, `turn_ceiling`, `max_turns`,
  `stagnation`, `read_marathon`, `llm_error`, `cancelled`.

### Comandos Tauri disponíveis (`apps/rex-desktop/src/lib.rs`)

`info`, `index_status`, `doctor`, `sessions`, `session_id`, `new_session`, `roster`,
`cancel_turn`, `respond_approval`, `run_turn`, `run_team`.

Evento único: **`turn-event`** (payload = `TurnEvent`).

## 2. O diagnóstico do "chat que só mostra a última mensagem"

Não é um bug de CSS — é ausência de fonte de dados na API da janela.

1. **A UI apaga o log a cada envio.** `apps/ui/main.js` (`send`, `sendTeam`) faz
   `log.textContent = ""` antes de rodar o turno. Tudo que existia some.
2. **Não há comando para ler uma sessão.** `sessions()` devolve só `SessionInfo`
   (`id`, `turns`, `bytes`, `updated_ms`, `last_query`, `last_stop`) — metadados. O
   conteúdo está no disco, em `.rex/sessions/<id>.jsonl`.
3. **O Rust já sabe ler isso.** `crates/rex-session/src/lib.rs` tem
   `Session::lines() -> Vec<Line>` e `read(path) -> Vec<Line>`, onde
   `Line` = `header | turn{n} | user{text} | tool{round, name, target, chars, blocked,
   action} | answer{text} | stop{reason, rounds, tokens}`. Falta **expor** isso como
   comando Tauri (ex.: `session_transcript(id)`).
4. **A retomada já é contínua; a tela não.** `resume_text(path, turns, max_chars)`
   realimenta o modelo com os últimos turnos fechados — mas `Line::User`/`Answer`
   são gravados com `clip(text, 4_000)`. Ou seja: o histórico no disco é *truncado por
   linha*. Para uma thread fiel seria preciso gravar o texto completo (ou um arquivo
   paralelo), decisão que cabe ao lado Rust.

### Consequência para o desenho

A UI de chat precisa de duas coisas que hoje não existem:

- **um comando de leitura da sessão** (`session_transcript`), devolvendo as `Line` em
  ordem → a thread contínua, com os turnos anteriores e as ferramentas de cada turno;
- **uma regra de render por turno**: `user` → bolha do pedido; `tool` (agrupado por
  `round`) → trilha colapsável de ferramentas; `answer` → resposta; `stop` → rodapé
  de parada/tokens.

Sem (1), a janela continuará mostrando só o que chegou no stream do turno corrente.

## 3. Multi-sessão e multi-agente — onde cada coisa aparece

- **Multi-sessão** já existe no backend: `new_session(id?)` troca a sessão corrente,
  `sessions()` lista as do workspace (mais recente primeiro). Hoje a UI expõe isso num
  `<select>` no cabeçalho — péssimo. Vira a **lista de chats** na sidebar.
- **Multi-agente** é a *equipe* (`run_team`): `roster()` devolve `[{name, role,
  instructions}]` (dois papéis por padrão: `dev` e `revisor`), `run_team` aceita
  `roster` e `max_rounds`, e o stream traz `team_round`, `team_message` e
  `team_agent{agent, inner}`. Ou seja: **agentes não são sessões** — são participantes
  de uma sessão. A sidebar deve listar agentes/papéis como *entidades de trabalho* e
  os chats (sessões) como o histórico.

## 4. Decisões de arquitetura do front

| Decisão | Por quê |
| --- | --- |
| React + Vite em `apps/ui`, `base: "./"` | O app era 435 linhas de HTML/CSS + 407 de JS imperativo; a exigência de "design system por seção", gráficos e i18n pede componentes. `base: "./"` mantém os assets relativos, que é o que o `tauri.conf.json` (`frontendDist: "../ui"`) serve. |
| `index.ds.html` como entrada do design system | O `index.html` + `main.js` atuais **são o app legado e o alvo do teste de contrato** `crates/rex-service/tests/contract_ui.rs` (ele usa `include_str!("../../../apps/ui/main.js")` e exige que todo `ev.campo`, `m.campo`, `report.campo`... exista no JSON do Rust, e que o `switch (ev.kind)` cubra exatamente as variantes). Reescrever a UI em React **quebra** esse teste. Por isso o DS nasceu separado; a migração de `main.js` para React é o passo seguinte e exige decidir o que fazer com o contrato (reescrevê-lo para os novos arquivos, ou manter um `main.js` ponte). |
| Ícones: subset gerado, sem runtime Iconify | `@iconify-json/solar/icons.json` tem ~10.400 glifos / 13 MB — importar direto jogou **14,7 MB** no bundle. `npm run icons` recorta só os glifos usados (`src/ui/solar-subset.json`) e o bundle caiu para **840 kB** (252 kB gzip). `npm run check:icons` falha se algum nome de `Icon.jsx` não existir no pacote. |
| Fontes self-host (`@fontsource-variable/*`) | `tauri.conf.json` tem CSP `default-src 'self'` — o Google Fonts CDN (`fonts.googleapis.com`) seria **bloqueado** no webview. Inter Variable (UI) + JetBrains Mono Variable (código), empacotadas. |
| i18n: i18next, default `en-US`, + `pt-BR` e `es-ES` | Locales em `src/i18n/locales/*.js`, todos com o mesmo conjunto de chaves (o smoke test confere). Idioma inválido cai para `en-US`. |
| Tema por `data-theme` no `<html>` | Só troca variáveis CSS (`tokens.css`), nenhuma regra muda; persiste em `localStorage`. |

## 5. O que já está entregue (nesta etapa)

`apps/ui/src/`:

- `styles/tokens.css` — cores (surface 0..4, line, text, accent, ok/warn/fail/info),
  tipografia, espaçamento (--space-1..10), raios, sombras, foco. Dark e light.
- `styles/base.css` — reset, scrollbar, foco visível, seleção.
- `styles/components.css` — Button, Field, Card, Badge, Chip, Banner, Dialog, Empty,
  Skeleton, Stat, Table, Tabs, Approval, **shell** (sidebar de agentes/chats + thread
  + composer).
- `ui/Icon.jsx` — 53 glifos Solar Bold Duotone inline (`fill="currentColor"`), com
  `MISSING` para detectar nome quebrado.
- `ui/Button.jsx`, `ui/Field.jsx` (Input/Select/Textarea/Switch/Checkbox),
  `ui/Feedback.jsx` (Badge/Banner/Chip/Dialog/Empty/Skeleton),
  `ui/Surface.jsx` (Card/KV/Stat/Table/Tabs), `ds/Chart.jsx` (recharts: `TurnsArea`,
  `ToolsBar`).
- `ds/DesignSystem.jsx` — a página, em 8 seções: foundations, icons, buttons, forms,
  data, navigation, overlays, shell.
- `shell/ShellPreview.jsx` — a proposta de shell: sidebar com **agentes** (papéis) e
  **chats** (sessões), thread **contínua** (vários turnos empilhados, ferramentas
  agrupadas, rodapé de parada) e composer. É mock com dados de exemplo: existe para
  fixar o desenho antes de ligar no backend.

Verificação (real, executada):

```
cd REX/apps/ui
npm run icons        # gera o subset (53 glifos)
npm run check:icons  # falha se algum nome de icone nao existe no pacote
npm run smoke        # render em jsdom: 8 secoes, i18n, tema, shell
npm run build        # 840 kB js / 36 kB css
npm run dev          # abre /index.ds.html no navegador
```

`scripts/smoke.mjs` monta o app em jsdom e falha em erro de console — foi ele que
pegou dois defeitos reais durante a construção (botão dentro de botão no item de chat,
e um `onClick` chamando função inexistente).

## 6. Próximos passos (ordem sugerida)

1. **Rust: comando `session_transcript(id)`** devolvendo `Vec<Line>` da sessão
   (a UI precisa disso para a thread contínua). Teste em `rex-service`.
2. **Rust: decidir sobre o truncamento** de `Line::User`/`Answer` em 4 000 chars
   (`rex-session::MAX_TEXT`) — hoje a thread reaberta perde o fim das mensagens longas.
3. **UI: ligar o shell no backend** — `invoke` real, `listen("turn-event")` mapeando
   cada variante para componente (a função `describe` de `main.js` é o ponto de
   partida da tabela).
4. **Contrato**: reescrever `crates/rex-service/tests/contract_ui.rs` para os novos
   arquivos (ou manter `main.js` como ponte) — sem isso, apagar `main.js` quebra o
   `cargo test`.
5. Sidebar: agrupamento por workspace, busca, renomear/arquivar sessão (exige backend).
