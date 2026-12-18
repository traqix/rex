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

## F6 — Casca Tauri ✅
- `rex-service` (fora da janela): `TurnService`, cancelamento, `LlmSource`, `TurnReport`.
- `apps/rex-desktop`: comandos `info`, `index_status`, `run_turn`, `cancel_turn`; evento `turn-event`.
- `apps/ui`: painel de índice, stream de eventos, métricas, botão parar.
- Critério: janela abre, turno roda em thread separada, UI mostra stream de progresso. ✅

## F7 — Próximas fases ⏳
1. **actionplan** ✅ — antecipar *ação* (write/edit + comando de teste) e não só leitura.
   `rex_agent::actionplan::plan_action` (ADR-014); 7 unit + 3 e2e.
2. **batch com dependência e paralelismo** ✅ — `id`/`depends_on` + ondas
   (`plan_waves`), fan-out em `thread::scope` (lotes de 4) para ferramentas de leitura e
   `run_command`/`web_fetch`; escrita fica sequencial. Recusa ciclo, id repetido,
   dependência desconhecida e `batch` aninhado como texto (ADR-015); 9 unit em
   `rex-tools::batch`.
3. **cache de tool por argumento** ✅ — `rex_tools::cache::ToolCache` (ADR-016): chave
   canônica nome+args, só ferramentas puras, hit devolve `novelty = false`, qualquer
   ação limpa o cache, falha/bloqueio não entram; 7 unit + 5 e2e (`tool_cache_e2e`).
4. **shell persistente** ✅ — `rex_tools::pshell::PersistentShell` (`cmd /K` / `sh` de longa
   vida sob `Mutex`, sentinela + `errorlevel`, timeout mata o interpretador e ele é reerguido,
   `cwd` reinjetado, ambiente sobrevive, degrada para `StdShell`) (ADR-017); `default_shell(&cfg)`
   escolhe por `REX_PERSISTENT_SHELL`; 8 unit + 4 e2e (`persistent_shell_e2e`).
5. **indexação incremental** ✅ — `rex_index::cache` (`.rex/index.json`, versionado, chave
   raiz + caminho/mtime/tamanho) e `rex_index::handle::{IndexHandle, IndexWatcher}` (mutex + delta
   `parsed`/`reused`/`added`/`changed`/`removed` por atualização, vigia de metadados em thread
   própria com `check() -> bool`); `Agent::with_index` compartilha o índice entre turnos e
   `Metrics` ganhou `index_parsed`/`index_reused`; CLI `rex index --watch` (ADR-018).
   5 unit em `rex_index::handle` + 5 em `rex_index::cache` + 3 e2e (`index_handle_e2e`).
5b. **vigia nativo** ✅ — `rex_index::watch`: motor `notify` (ReadDirectoryChangesW / FSEvents /
   inotify) com debounce de 120 ms, filtro de pastas ignoradas (`is_ignored`) e `Engine::Native`
   observável; queda automática para polling quando o sistema nega o registro ou o canal cai;
   `TurnService::watch_index` e `rex index --watch` mostram o motor (ADR-019); 3 unit em
   `rex_index::watch` + 3 e2e (`watch_e2e`).
5c. **grafo de referências** ✅ — `rex_index::refs`: tokenizador léxico (strings e comentários fora),
   referência = chamada (`nome(`) ou qualificada (`.nome`, `::nome`, `->nome`), declaração descartada
   (palavra declarativa antes), fronteira de identificador (`retry_after` não casa com `retry`),
   `RefGraph` (referencers/callees/callers_of_file), `Impact` transitivo com profundidade e
   `visited`; cache em disco v2 carrega `refs`; `ContextPlanner` emite `IMPACTO (quem usa o que foi
   pedido)` em `messages[0]`; `Metrics.anticipated_refs`; CLI `rex index --refs NOME` e
   `--impact NOME [--depth N]` (ADR-020); 8 unit em `rex_index::refs` + 3 e2e (`impact_e2e`).
5d. **compactação por resumo** ✅ — `rex_budget::summary`: o stub que substitui o resultado estigado
   carrega `nome(args)` (ordem canônica) + até 6 **linhas-âncora** (assinatura de erro, `arquivo:linha`,
   `exit=`, `[web_fetch]`, primeira linha); `has_location` exige `/`, `.` ou `\` antes do `:` (horário
   de log não vira âncora); `Compaction { dropped, anchor_lines }`, `Metrics.compacted_anchors`,
   `TurnEvent::Compacted { anchors }` e painel mostram a contagem (ADR-021); 8 unit em
   `rex_budget::summary` + 3 e2e (`compaction_e2e`).
6. **AST real do Rust** ✅ — `rex_index::ast::RustAst` (`syn` 2, features `full`;
   `proc-macro2/span-locations`) atrás do trait `SymbolExtractor`: `line`/`end_line` do `span`,
   `impl Foo` fora do outline (itens viram `Method`), `doc` dos atributos `#[doc]`, `fn` em
   comentário/string não vira símbolo; `syn` falha → `extract_symbols_ex` cai no léxico (índice
   nunca perde arquivo) e devolve `ast: bool`; cache v3 (`CachedFile.ast`/`IndexedFile.ast`),
   `BuildStats.ast_files`, `rex index` imprime `(M com AST)`, painel `AST: M/N` (ADR-022);
   7 unit em `rex_index::ast` + 3 e2e (`ast_e2e`).
6b. **AST do Python + grafo por AST** ✅ — `rex_index::pyast::PyAst` (`rustpython-parser` /
   `rustpython-ast`, features `visitor`/`location`): `class`/`def`/`async def`
   (`Method` dentro de classe, `Function` fora), docstring por `Constant::Str`, função
   aninhada não entra no outline, linha/fim pelo `range` do parser (decorador não é a
   linha do símbolo); `pyast::refs` (chamada/atributo do visitor) e `ast::refs`
   (`syn::visit`: `ExprCall`/`ExprMethodCall`/`ExprField`/`ExprPath` com **todos** os
   segmentos — `Foo::new()` marca `Foo` e `new`; nomes de `let`/parâmetro são locais e não
   viram referência); `extract_refs` escolhe AST quando há parser e cai no léxico quando
   não faz parse; cache v4 (ADR-023); 9 unit em `rex_index::pyast` + 4 unit de refs por
   AST em `rex_index::ast`.
6c. **AST do JS/TS** ✅ — `rex_index::jsast::JsAst` (`tree-sitter` + gramaticas
   `tree-sitter-typescript`, C compilado pelo `cc` no build): `function`/`class`/
   `method`/`interface`→`Trait`/`enum`→`Enum`/`type`→`Const`, `const f = (…) => …`
   vira `Function` (nao `Const`), funcao aninhada fora do outline, linha/fim por
   `start_position`/`end_position`, `doc` do comentario irmao anterior (subindo para o
   `export`) com as tags `@param` fora; `jsast::refs` (chamada, metodo, `new`,
   `member_expression`; `template_string` desmontada, string/comentario fora);
   `parse` com erro devolve `None` → lexico; cache v5 (ADR-032);
   11 unit em `rex_index::jsast` + 5 e2e (`js_ast_e2e`). Fecha a excecao do ADR-023:
   **317 testes, 0 falhas.**
  7.1 **Go e Java com AST** ✅ — `gojava.rs`: `function_declaration`→`Function`,
  `method_declaration`(Go)→`Method`, `type_spec struct_type`→`Struct`,
  `interface_type`→`Trait`, Java `class`/`record`→`Class`, `interface`→`Trait`,
  `enum`→`Enum`, `method`/`constructor`→`Method`; classe aninhada entra, classe local
  não; linha/fim por `start_position`/`end_position`, anotação (`@Override`) não desloca
  a linha; `doc` do comentário acima com `@tag` fora; refs de `call_expression` /
  `method_invocation` / `object_creation_expression`; `.kt` e sintaxe quebrada caem no
  léxico; cache v6 (ADR-033); 16 unit + 5 e2e (`gojava_ast_e2e`).
  **338 testes, 0 falhas.** Cobertura de AST fechada: Rust, Python, JS/TS, Go, Java.
7. **histórico e sessões** ✅ — crate `rex-session` (`.rex/sessions/<id>.jsonl`
   append-only, `kind` por linha: `Header`/`Turn`/`User`/`Tool`/`Answer`/`Stop`; numeração
   `max(Turn)+1` recalculada do disco); **retomada é resumo, não replay** — os últimos N turnos
   fechados (pedido, resposta, parada, voltas, tokens, arquivos) entram no prompt em
   `=== HISTORICO DA SESSAO ===`, resultado de ferramenta **não** volta (o disco mudou);
   `Agent::run_turn` virou wrapper (`begin_turn` → `run_loop` → `end_turn`) para fechar o turno
   em **toda** saída (teto, erro, cancelamento); `TurnService` mantém a sessão da janela
   (`session_id`/`new_session`), `TurnReport.session`, `Metrics.resumed_chars`,
   `REX_SESSIONS=off` desliga; CLI `rex turn --session new|ID` e
   `rex sessions [--show ID] [--resume ID]` (ADR-024); 8 unit em `rex_session` + 4 e2e
   (`session_e2e`: retomada, sessão nova isolada, desligado não escreve, cancelamento fecha).
8. **multi-agente** ✅ — `rex_core::bus` (canal tipado: `note`/`handoff`/`ask`/`done`, cursor por
   participante, `Bus` com `Mutex` tolerante a veneno, `Member` no `ToolContext`),
   `rex_tools::bus` (`send_message`/`read_messages` como ferramenta de verdade, `kind` textual
   e `to` lista ou `*`), `rex_team` (rodadas: 1ª todos, depois só quem tem mensagem não lida;
   `Agent` com `history` entre rodadas e `extra_prompt` do canal; `Metrics.channel_calls` não
   conta como progresso; tetos `max_rounds`/`round_ceiling`/`stagnation_limit`; CLI `rex team`)
   (ADR-027); 11 unit em `rex_core::bus` + 8 em `rex_tools::bus` + 7 em `rex_team`.
9. **aprovação humana + diff** ✅ — `rex_tools::guard` (classificação de risco por segmento,
   aspas descartadas, `rm` recursivo/glob, `git reset --hard`/`clean -f`/`push --force`,
   `del`/`rmdir`/`Remove-Item`, `format`/`dd`, `shutdown`, DDL, fork bomb; falso positivo
   aceitável), `rex_tools::gate::Gate` (`REX_APPROVAL=off|destructive|always`, default
   `Destructive`, sem aprovador não executa e explica), `rex_tools::diff` (unificado próprio,
   `preview` corta em fronteira de linha) e `rex_service::ApprovalDesk` (bloqueia a thread do
   turno no `Condvar`, prazo = Deny, `deny_all()` no cancelar). `ToolOutput.diff` +
   `approval_denied`, `TurnEvent::ApprovalRequested { id, what, summary, detail }`, comando
   Tauri `respond_approval`, painel `<section id="approval">` com diff e Permitir/Negar
   (ADR-025); 9 unit em `guard`, 5 em `gate`, 5 em `diff`, 5 em `approval`, 7 e2e em `approval_e2e`.
   Pendente do item: tema claro/escuro.
10. **Empacotamento** ✅ — `scripts/package.ps1` (confere versão + ícones antes do build,
   `cargo build --release -p rex-cli`, e `-Bundle` → `cargo tauri build --ci`; `-Target`
   para cross-compile; lista os artefatos com tamanho); metadados de instalador no
   `tauri.conf.json` (`publisher`/`copyright`/`category`/`shortDescription`/`longDescription`/
   `licenseFile` MIT); `tauri.windows.conf.json` (NSIS `currentUser`, pasta REX) e
   `tauri.macos.conf.json` (`minimumSystemVersion` 10.15); `make-icons.ps1` gera `.icns`
   (chunks `ic07`..`ic10` montados dos PNGs, sem Xcode) além de PNG/ICO;
   `rex --version` (versão + OS/ARCH) e `--help` listam `--version` (ADR-026);
   `crates/rex-cli/tests/version_contract.rs`: 6 testes de contrato (versão única em
   workspace ↔ CLI ↔ app ↔ tauri.conf, ícones existem, metadados preenchidos);
   3 unit na CLI. **246 testes no workspace, 0 falhas.**
11. **equipe na casca** ✅ — `rex_service::team` (`TurnService::run_team`/`spawn_team`,
   `TeamReport`/`AgentAnswer`, `LlmSource` → `LlmFactory`, gate de aprovação e índice
   vivo herdados, `with_session_base("<sessao>-equipe")` → um `.jsonl` por participante);
   `TurnEvent::{TeamRound, TeamMessage, TeamAgent}` (com `msg_kind`, porque `kind` é o
   tag do serde; `TeamAgent` embrulha o evento do agente); mesmo `running` do turno
   simples (um trabalho por vez, cancelar vale para todos); comando Tauri `run_team`;
   botão `Equipe` no painel + `case` dos três eventos (ADR-029); `team_service_e2e`
   (5 e2e). **294 testes no workspace, 0 falhas.**
12. **fecho do laço da janela** ✅ — seletor de sessões (`TurnService::sessions` +
   `SessionInfo`, lista vazia com histórico desligado e `new_session` com a mesma
   guarda), seletor de papéis (`RoleInfo`, `roster_info`, `roster_specs` por nome —
   ordem preservada, nome desconhecido = `Err`), campo de rodadas, painel de respostas
   por papel e 4 comandos Tauri (`sessions`, `session_id`, `new_session`, `roster`);
   2 testes de contrato novos contra o JS real (`sess.*`/`role.*`) (ADR-030).
   **301 testes no workspace, 38 suítes, 0 falhas.**

    **Bug de testabilidade corrigido no caminho (ADR-031):**
    `crates/rex-core/tests/env_contract.rs` era intermitente por construção —
    `with_env()` carrega o `.env` a partir do diretório atual, e em `cargo test` o cwd é
    `crates/rex-core`, então a cadeia subia até o `REX/.env` do desenvolvedor
    (`REX_TURN_CEILING=64`) e cravava isso no `std::env`. Como ambiente real vence
    `.env`, o `=7` do tmpdir perdia conforme a ordem dos testes. Correção: `EnvGuard`
    (RAII, salva/limpa/restaura) + `ENV_LOCK` (serializa, porque `std::env` é global)
    nos 4 testes. Prova: `cargo test -p rex-core --test env_contract` 10× → 10/10 com
    `4 passed`. Nada em produção mudou (a precedência ambiente > `.env` é a correta).

## Pendências conhecidas (fora do escopo das fases)
- nenhuma das anotadas: tema claro/escuro e painel de respostas por papel foram fechados
  no item 12 (ADR-030).

## F7.17 — Diagnóstico de ambiente ✅

13. **`rex doctor` + marcadores de build** ✅ — `rex_service::doctor` (`diagnose`,
    `diagnose_service`, `diagnose_with` com ambiente injetado) junta num relatório os cinco
    lugares que antes exigiam cinco comandos: chave do modelo **mascarada** com a origem,
    índice do workspace (arquivos/fontes/símbolos/referências, delta, cache e **AST por
    linguagem** com `aviso` quando algum arquivo caiu no léxico), comportamento do chassi
    (shell, aprovação, histórico, web, contexto) e sessões gravadas. Nunca chama o modelo,
    nunca abre rede, nunca executa shell: `healthy` é `fails == 0` e aviso não é falha. CLI
    `rex doctor [--root DIR] [--json]` sai sempre 0. O `actionplan` ganhou os marcadores de
    build das linguagens que já têm AST: `go.mod` → `go test ./...`, `pom.xml` →
    `mvn -q test`, `build.gradle`/`.kts` → `gradle test` (ADR-034).
    **Testes: 4 e2e em `doctor_e2e` + 8 unit em `rex_service::doctor` + 2 unit em
    `rex_agent::actionplan`. Total no workspace: 351 passed, 0 failed, 0 warnings.**
- Fora do produto: `apps/ui/main.js` continua sem teste de execução (não há navegador no
  CI); o que o protege é o contrato de campos em `crates/rex-service/tests/contract_ui.rs`,
  que lê o JS real e compara com o JSON que o Rust serializa.

## F7.18 — Diagnóstico na janela ✅

14. **O `doctor` na casca** ✅ — comando Tauri `doctor` (o mesmo `diagnose_service` da CLI),
    chip de saúde no cabeçalho (`saudável` / `N aviso(s)` / `N falha(s)`) e diálogo agrupado
    por `group` com `level`, `value` e `hint`. O `contract_ui.rs` passou a cobrar `doc.*` e
    `chk.*` e a lista fechada de níveis (`ok`/`info`/`warn`/`fail`) — o CSS pinta por ela.
    **Teste: 1 em `contract_ui`. Total no workspace: 352 passed, 0 failed.**

## F7.19 — Compactação ancorada no índice ✅

15. **Âncora estrutural no stub** ✅ — o resumo da compactação (ADR-021) passou a dizer **o
    que havia** na faixa lida: `estrutura: src/x.rs linhas 10-40/120 · function retry_after
    (12-30), struct Caixa (32-40)`, com os símbolos que o índice conhece naquela faixa. A
    releitura pós-compactação passa a pedir `read_file(path, offset, limit)` em vez de
    reabrir o arquivo inteiro. `rex-core::structure` (tipos + `keys_of`), `rex-index::structure`
    (consulta) e `rex-budget::summary::structural_line` (texto) — ligados por trait, então
    `rex-budget` continua sem depender de `rex-index` (ADR-036).
    Sem índice (ou arquivo criado no meio do turno), o stub fica como era: nada de linha
    errada. Métrica nova `compacted_structural` no painel e no evento `Compacted`.
    **Testes: 15 novos (5 + 2 + 5 unit + 3 e2e). Total no workspace: 367 passed, 0 failed.**

- [x] **F7.20 — releitura pós-compactação ampliada até o símbolo inteiro (ADR-037).**
   A compactação estiga o resultado e o grant da faixa vai com ele: a releitura é
   **atendida**, não bloqueada. O chassi então usa o índice para uma coisa só: se a
   faixa pedida **corta um símbolo** (`StructSym::clipped`), a chamada é reescrita com
   `offset`/`limit` cobrindo o símbolo inteiro (`expand_range`) — uma volta entrega a
   função completa em vez de meia função. Zero LLM: a decisão sai do índice em memória.
   Sem índice (ou símbolo já inteiro, ou resultado ainda vivo), a chamada segue intacta
   e o gate de cobertura decide como sempre. Métricas novas `reread_resolved` e
   `reread_extra_lines`, com linha "releitura" no painel da janela.
   **Testes: 4 e2e (`reread_e2e`). Total no workspace: 378 passed, 0 failed.**

- [x] **F7.21 — releitura ampliada também dentro do `batch` (ADR-038).**
  A F7.20 só olhava chamada de topo: `read_file` dentro de `calls` era despachado por
  `rex-tools::batch::run` com a faixa crua. Agora o `batch` aceita um hook opcional
  (`BatchHook::expand(tool, args)`) chamado item a item antes do `dispatch`, e o chassi
  (`rex_agent::reread::BatchWiden`) responde com o mesmo `matched`/`widen` — resolvido por
  **argumentos** (`resolve_range`), porque item de batch não é `ToolCall`. `rex-tools`
  continua sem saber o que é índice ou compactação. Item com `depends_on` **não** é
  reescrito (pode ser lido depois de uma escrita da mesma leva: a faixa do índice seria a
  de antes, e o modelo receberia faixa errada com cara de certa). Contabilidade nas mesmas
  métricas (`reread_resolved`, `reread_extra_lines`). `read_files` no batch fica de fora.
  **Testes: 8 novos (5 unit + 3 e2e em `reread_batch_e2e`). Total no workspace: 386 passed, 0 failed.**

- [x] **F7.22 — compactação ancorada no `RefGraph`: o papel do símbolo no stub (ADR-039).**
  A âncora estrutural (ADR-036) dizia o que e onde; agora diz **quanto importa**:
  `function retry_after (12-30) chama 3, usado por 7`. `rex_index::structure::answer_with(index, graph, key)`
  preenche `StructSym::calls_out`/`called_by` a partir de `RefGraph::callees`/`referencers`
  (`RefGraph::role`); `answer(index, key)` fica devolvendo zeros (sem grafo, sem palpite).
  `IndexHandle::read_graph` constrói o grafo sob demanda e o reaproveita enquanto a
  geração não muda (`graph_for`), então várias compactações no mesmo turno pagam uma vez.
  `summary::role_of` só imprime o que é diferente de zero (símbolo folha e sem uso sai
  idêntico ao formato anterior); `rex-budget` continua sem depender de `rex-index`.
  **Testes: 5 unit + 3 e2e em `role_stub_e2e`. Total no workspace: 394 passed, 0 failed.**

- [x] **F7.23 — faixa por arquivo em `read_files` (ADR-040).**
  `paths` aceitava só strings e um `limit` único valia para todos; agora cada item pode
  ser `{"path", "offset", "limit"}` com faixa própria, herdando do topo o que não declarou.
  A tradução é **uma só** (`rex_core::structure::read_keys`): a leitura e a âncora
  estrutural do stub leem a mesma faixa — se divergissem, o stub diria uma coisa e a
  leitura entregaria outra. `read_files` sem `limit` nenhum passou a fechar em
  `READ_FILES_DEFAULT_LIMIT` (120), que é o que a ferramenta sempre fez de fato; antes a
  chave ia aberta (`to = None`) e o stub dizia "até o fim" num arquivo de 900 linhas.
  `rex index --outline` passa a imprimir o papel de cada símbolo (`chama N, usado por M`),
  o mesmo número do stub, agora para todos os símbolos do arquivo de uma vez.
  **Testes: 6 unit (4 em `rex-core::structure`, 2 de spec) + 2 e2e em `read_files_range_e2e`.
  Total no workspace: 399 passed, 0 failed.**

- [x] **F7.24 — ampliação pós-compactação para `read_files` (ADR-041).**
  A objeção que segurou a F7.21 caiu com o ADR-040: `paths` já expressa faixa por arquivo.
  A releitura de um `read_files` estigado agora amplia **entrada por entrada** — string vira
  `{"path", "offset", "limit"}`, objeto ganha os seus, o resto dos argumentos fica como veio.
  `rex_core::structure::read_keys_indexed` (posição no array + chave) e `with_entry_range`
  (reescrita daquela posição) são a gramática única, a mesma que a leitura usa;
  `reread::repetida` compara nome + argumentos canônicos (a agrupada não é `ToolCall`, então
  `resolve_range`, que só conhece `read_file`, não servia). Item de `batch` com `read_files`
  também amplia; `depends_on` continua fora. Métricas as mesmas, sem campo novo.
  **Testes: 5 unit (3 `rex-core::structure`, 2 `rex_agent::reread`) + 3 e2e em
  `reread_read_files_e2e`. Total no workspace: 408 passed, 47 suítes, 0 failed.**

- [x] **F7.25 — `depends_on` seletivo + grafo visível (ADR-042).**
  `depends_on` deixou de barrar a ampliação por si só: a pergunta virou "a dependência
  escreve?". Allowlist de leitura (`NAO_ESCREVE`) + fecho transitivo por `ids_sujos`:
  ferramenta desconhecida conta como escritora (conservadorismo do lado de não ampliar).
  `IndexStatus.refs` + linha `referências` no painel + item `indice.grafo` no `doctor`.
  **Testes: 2 unit (`rex_agent::reread`) + 2 unit (`rex_service::doctor`) + 2 e2e em
  `reread_batch_e2e`. Total no workspace: 414 passed, 0 failed.**


## F7.26 — Nomes no papel do símbolo + `rex team --roles` (ADR-043)

- **Papel com nome, não só contagem.** `StructSym` ganhou `callees`/`callers`; o
  `RefGraph::role_names` devolve a lista **completa** até `MAX_NAMED_ROLE = 4` nomes e
  volta vazia acima disso (ou quando algum uso cai fora de símbolo) — aí o texto cai na
  contagem de sempre. O stub passa a dizer `function hub_0 (5-7) chama folha_0, usado
  por usa_0` em vez de `chama 1, usado por 1`.
- **`rex team --roles dev,revisor`.** A CLI passou a usar `TurnService::roster_specs`
  (a **mesma** validação da janela): nome desconhecido é recusa com saída 2, a ordem do
  pedido é preservada e `--roles` ausente segue com a equipe padrão.
- **Testes: 2 unit (`rex_index::refs`) + 3 unit (`rex_budget::summary`) + 1 unit
  (`rex-cli`). Total no workspace: 421 passed, 0 failed.**


## Riscos e mitigação
| Risco | Mitigação |
|---|---|
| Compactação ainda gera releitura | métricas `read_lines_overlap`/`compacted_results` por turno |
| Rede lenta trava o turno | `web_timeout_ms` + teto de bytes + `WebDisabled` em teste |
| Extrator erra em páginas densas | bruto em `.rex/webfetch/`, filtro por `focus`, fallback opcional `trafilatura` |
| Crescimento do chassi | teto de 600 linhas por arquivo (regra herdada) e 1 responsabilidade por módulo |
