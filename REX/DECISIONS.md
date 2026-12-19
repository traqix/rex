# ADRs — decisões do REX (herdadas dos erros e acertos do harness Python)

Formato: contexto → decisão → consequência.

## ADR-001 — Rust no núcleo, Tauri só como casca
**Contexto:** portabilidade macOS exigida; o Python pedia venv + deps por plataforma.
**Decisão:** todo o chassi em crates Rust; Tauri (v2) apenas empacota UI + IPC.
**Consequência:** binário único, `cargo test` offline, e a UI nunca contamina a política.

## ADR-002 — Portas (traits) em vez de chamadas diretas
**Contexto:** no Python, teste de rede exigia monkeypatch de `urllib`.
**Decisão:** `LlmClient`, `ShellRunner`, `Fetcher` em `rex-core::ports`.
**Consequência:** suíte determinística; transformar HTTP em mock é trocar 1 struct.

## ADR-003 — Compactação com trigger 16 / alvo 8
**Contexto:** com `tool_keep_full=4` e trigger 8, um `batch` de 5 perdia 5 de uma vez, a
cobertura caía e o modelo relia — 41 chamadas / 2,3M tokens de prompt registrados.
**Decisão:** `trigger = keep_full + slack = 16`; alvo 8.
**Consequência:** uma volta de `batch` cabe inteira; perda por compactação vira episódica.

## ADR-004 — Teto total sempre ligado (30), mas desligável por env
**Contexto:** todas as travas do Python eram de *sequência* (10 sem novidade, 16 sem ação);
1 escrita a cada 15 leituras zerava tudo e o turno corria indefinidamente.
**Decisão:** `turn_ceiling = 30` por default; `REX_TURN_CEILING=0` desliga.
**Consequência:** custo máximo por turno é conhecido de antemão.

## ADR-005 — Cobertura reconstruída de *grants*
**Contexto:** manter cobertura mutável ficava dessincronizado quando a compactação estigava
um resultado (o modelo via "bloqueado" para algo que não estava mais no contexto).
**Decisão:** cobertura é função dos grants vivos (`from_grants`); estigar = descartar o grant.
**Consequência:** I2 e I3 são cheque automáticos, não convenção.

## ADR-006 — Saída grande fora do contexto
**Contexto:** `run_command` trazia HTML/log cru e cortava no meio, custando 15k chars por volta.
**Decisão:** acima de 2 000 chars, grava em `.rex/toolout/`, devolve 8 linhas de cabeça +
25 de cauda + caminho.
**Consequência:** custo fixo por comando; o modelo lê o resto só se precisar.

## ADR-007 — Extração web sem dependência de DOM
**Contexto:** `lxml`/`trafilatura` quebram instalação no Windows (wheels) e trazem 30MB.
**Decisão:** tokenizador próprio sobre `&str`; `encoding_rs` só para charset.
**Consequência:** zero dep de terceiros no caminho crítico; `trafilatura` fica como opcional
de outro crate, não do chassi.

## ADR-008 — `<nav>/<footer>/<aside>`: texto sai, links ficam
**Contexto:** remover a moldura inteira matava a navegação; manter o texto enchia o prompt de menu.
**Decisão:** descarta texto, preserva `href` coletados.
**Consequência:** prompt limpo e o modelo ainda é capaz de seguir "próximo".

## ADR-009 — SSRF bloqueado por padrão, inclusive IP literal e `localhost`
**Contexto:** o serviço local em `127.0.0.1:8765` ficaria acessível via `web_fetch`.
**Decisão:** `validate_url` recusa esquema != http(s), host local/`.local`, IP privado,
loopback, link-local, CGNAT, `::1`, `fc00::/7`, `fe80::/10`; opt-in por `REX_ALLOW_PRIVATE_HOSTS=1`.
**Consequência:** a ferramenta não vira vetor interno; o opt-in cobre o caso de intranet.

## ADR-010 — Antecipação imune à compactação
**Contexto:** o bloco preparado antes da 1ª volta era estigado como qualquer mensagem.
**Decisão:** antecipação entra **dentro de `messages[0]`** (system), nunca como mensagem própria.
**Consequência:** o contexto barato não se perde; a compactação só mexe em resultado de tool.

## ADR-011 — Erro de ferramenta é texto, não exceção
**Contexto:** um `panic`/exceção no meio do batch derrubava a volta inteira.
**Decisão:** `ToolOutput.content` sempre; falha vira `"<tool> falhou: <motivo>"`.
**Consequência:** o modelo se recupera sozinho; o loop nunca aborta por tool.

## ADR-012 — Webplan antes da 1ª volta, não como ferramenta opcional
**Contexto:** depender do modelo chamar `web_fetch` custava 1 volta + tokens para algo que o
harness sabia (a URL estava no pedido).
**Decisão:** URL no pedido → fetch + limpeza + injeção antes da 1ª chamada; teto 6 000 chars,
no máximo 2 URLs, as demais ficam para a ferramenta.
**Consequência:** volta 1 já responde com conteúdo; `web_fetch` da mesma URL devolve
`LEITURA BLOQUEADA` (cobertura), não rebaixa a página.

## ADR-013 — Métricas de primeira classe
**Contexto:** dirigindo no escuro, não dava para separar "laço" de "tarefa longa".
**Decisão:** `TurnMetrics` obrigatório no retorno do turno e log `TURNO ok | voltas=… | tokens=… | metrics={…}`.
**Consequência:** cada otimização futura é medida antes/depois.

## ADR-014 — Antecipar *ação*, não só leitura (`actionplan`)
**Contexto:** a antecipação (ADR-002/ADR-012) encurtava a leitura, mas quem decidia o próximo
passo continuava sendo o LLM: pedido "crie notas.md" gastava 2-3 voltas para o modelo
descobrir o alvo, escolher `write_file` e depois achar o comando de teste do projeto.
**Decisão:** `rex_agent::actionplan::plan_action` — determinístico, sem rede e sem LLM — lê o
verbo do pedido (`crie`/`escreva`/`gere` → criar; `corrija`/`ajuste`/`edite` → editar), resolve
o alvo por extensão/caminho existente, checa se já existe no disco (escolhe `edit_file` ou
`write_file`) e propõe o comando de verificação por marcador do projeto (`Cargo.toml` →
`cargo test`; `package.json` → `npm test`; `pyproject.toml`/`tests/` → `pytest`). Entra em
`messages[0]` junto do resto, com a orientação de mandar os passos num único `batch`.
**Consequência:** o pedido de escrita chega pronto à 1ª volta (`metrics.anticipated_actions`,
`action_target`); pedido só de leitura não recebe plano (não polui prompt). Nada é executado
sem o modelo mandar: o plano é texto, não efeito colateral.

## ADR-015 — `batch` com dependência e fan-out paralelo
**Contexto:** o `batch` era um `for` em série: (a) 3 `web_fetch`/`run_command` independentes
pagavam a soma dos timeouts; (b) não havia como dizer "este passo só vale depois daquele" —
o modelo precisava de duas voltas para encadear escrita → leitura.
**Decisão:** cada item de `calls` aceita `id` (default = índice) e `depends_on` (lista de ids).
`plan_waves` monta ondas por nível de dependência (onda N = 1 + maior onda das dependências) e
recusa, como texto na própria chamada, `id` repetido, `depends_on` desconhecido, auto-dependência,
ciclo e `batch` aninhado. Onda com >1 chamada e todas as ferramentas em `PARALLEL_SAFE`
(`list_files`, `read_file`, `read_files`, `search_text`, `run_command`, `web_fetch`) roda em
`std::thread::scope` em lotes de `MAX_PARALLEL = 4`; escrita (`write_file`/`edit_file`) mantém a
onda **sequencial** para não corromper arquivo. A saída continua na ordem original do pedido.
**Consequência:** três requisições independentes custam 1 tempo de timeout em vez de 3; encadear
escrita → leitura volta a ser 1 volta do modelo, não 2. O gate de cobertura segue valendo: o
`read_file` da onda seguinte enxerga o que a escrita anterior gravou porque roda **depois** dela.

## ADR-016 — Cache de tool por argumento, semântica de "não aprendi nada"
**Contexto:** o gate de cobertura (`rex-readstate`) barra releitura do que está visível, mas
não barra **re-execução** da mesma chamada quando (a) o grant sumiu na compactação, (b) a
entrega foi parcial (`web_fetch` cortado por `max_chars`) ou (c) o mesmo batch repete a
chamada com os argumentos em ordem diferente. Cada re-execução custa rede/disco e uma volta.
**Decisão:** `rex_tools::cache::ToolCache`, criado e descartado dentro de `run_turn` (nunca
atravessa turnos). Chave = nome + `serde_json::Value` serializado (objetos em `BTreeMap`, logo
a ordem dos argumentos não muda a chave). Só ferramentas **puras** entram (`list_files`,
`read_file`, `read_files`, `search_text`, `web_fetch`); `write_file`, `edit_file`, `run_command`
e `batch` nunca. **Qualquer** resultado com `action == true` limpa o cache (o disco mudou).
Entram apenas resultados com `novelty == true`, não bloqueados e não vazios — falha é
transitória e deve ser re-tentada, bloqueio depende da cobertura do momento.
Um hit devolve o mesmo texto com o marcador `[cache] … (nao re-executou)` no topo e, o
essencial, **`novelty = false`**: repetir a mesma chamada deixa de zerar a estagnação do
orçamento, então o laço por repetição agora **para sozinho** em vez de gastar voltas.
**Consequência:** `metrics.tool_cache_hits` mede o ganho; o gate de cobertura continua sendo
o guarda de "já está no contexto" (bloqueio, não hit) e a primeira linha de defesa.

## ADR-017 — Shell persistente entre comandos do turno (F7.4)

**Problema:** cada `run_command` custava um `spawn` de interpretador (`cmd /C` ou `sh -c`).
No Windows isso são dezenas de milissegundos e um processo novo a cada chamada; e o estado do
interpretador (`set`/`export`, diretório corrente) nunca sobrevivia — o modelo repetia
pré-âmbulos (`cd ...`) em toda chamada.

**Decisão:** `rex_tools::pshell::PersistentShell` mantém **um** interpretador de longa vida
(`cmd /K` no Windows, `sh` interativo no resto) sob um `Mutex`. Cada comando recebe uma linha
sentinela única (`echo __REX_END_<n>__:%errorlevel%`) e a leitura para quando ela aparece; o
código de saída vem dela. Itens que o teste fixa:

- **Um spawn por sessão**, não por comando (`spawns()` é o contador observável).
- **Ambiente sobrevive** (`set`/`export` de um comando é visto pelo seguinte) — é o ganho.
- **`cwd` é reinjetado** em todo comando: o `cd` do modelo não vaza para a volta seguinte.
- **Comando que falha não derruba a sessão**; só `kill` por timeout (o processo morre e é
  reerguido no comando seguinte).
- **Degradação:** se o interpretador não subir, cai para `StdShell` e memoriza a decisão.
- No Windows o `PROMPT` é esvaziado no env do filho (senão o prompt `> ` vaza no stdout).

**Consequência:** `RexConfig::persistent_shell` (default `true`, `REX_PERSISTENT_SHELL=off`
volta ao `StdShell`); `rex_tools::default_shell(&cfg)` é o único ponto que escolhe, e CLI e
casca gráfica usam ele. 8 unit em `rex_tools::pshell` + 4 e2e (`persistent_shell_e2e`).

## ADR-018 — Índice incremental com cache em disco (F7.5)

**Problema:** `Index::build` relia **todo** arquivo-fonte do workspace em cada chamada — uma vez
por turno (`Agent::run_turn`), uma vez por abertura de painel (`index_status`) e uma vez por
`rex index`. Custava mais que o próprio turno em workspaces grandes e não aproveitava nada entre
chamadas.

**Decisão:** três peças, cada uma resolvendo um desperdício diferente:

1. **Cache em disco** (`.rex/index.json`): JSON com `version` (muda → cache inválido), `root`
   (trocou de workspace → inválido) e, por arquivo-fonte, `mtime_ms` + `len` (os dois batem →
   não relê nem re-extrai símbolos). Arquivo novo, alterado ou removido invalida só a si mesmo.
2. **`IndexHandle`** (mutex + delta): o índice vive uma vez por processo, `refresh()` devolve
   `Delta { parsed, reused, added, changed, removed }` e só serializa quando algo mudou.
3. **`IndexWatcher`**: thread própria que sonda metadados a cada `interval_ms` (default 1500 ms).
   **Optou-se pela sondagem de metadados, e não por `notify`:** `inotify`/`FSEvents`/`ReadDirectoryChangesW`
   têm API distinta por plataforma, exigem cobertura de teste por SO e podem perder eventos
   (buffer estourado); a sondagem só observa `mtime`/`tamanho`, é determinística, idêntica nos
   três SOs e o custo cai com o cache (nenhuma releitura quando nada mudou). `notify` continua
   possível atrás da mesma interface (`IndexWatcher`), se o custo de sondagem incomodar.

**Consequência:** `Agent::with_index(Arc<IndexHandle>)` — sem handle o agente cria um do zero
e guarda só para o turno (testes não mudam). `TurnService` tem **um** handle por serviço:
`index_status()` e todos os turnos compartilham o mesmo índice, e `watch_index(ms)` liga o
vigia. `Stats`/`IndexStatus` ganharam `reused`/`parsed` — a janela mostra o ganho do cache.
A primeira varredura (cache frio) é do tamanho do workspace; as seguintes leem só metadados.
`Metrics` do turno também carrega `index_parsed`/`index_reused`: sem isso o ganho não era medível
(era só uma afirmação). 5 unit em `rex_index::handle`, 5 em `rex_index::cache`, 3 e2e
(`index_handle_e2e`: 2º turno reusa e não volta ao disco, cache vale entre sessões, métricas no
JSON do relatório).

**Fora de escopo (consciente):** cache **de conteúdo** (o índice guarda
símbolos, não o texto do arquivo; `read_file` continua indo ao disco e é isso que mantém o gate de
cobertura honesto). `notify` deixou de estar fora de escopo em F7.6 — ver ADR-019.

## ADR-019 — Vigia nativo do índice (F7.6)

**Problema:** o vigia da F7.5 era um thread que chamava `refresh()` a cada `interval_ms`. Cada
tique paga `read_dir` + `stat` de **toda** a árvore do workspace (o cache só evita reler o
conteúdo, não evita as chamadas de metadados). Em repositório com milhares de arquivos e uma janela
aberta o dia inteiro, isso é CPU ociosa constante.

**Decisão:** trocar o **motor** do vigia, mantendo o contrato (`check() -> bool`, `drop` para o
thread, mesmo `IndexHandle`).

1. **Motor nativo (`notify` 9)**: `ReadDirectoryChangesW` (Windows), `FSEvents` (macOS), `inotify`
   (Linux) entregam o evento **quando o disco muda**; o thread dorme no canal (`recv_timeout`).
   O `RecommendedWatcher` é guardado **dentro** do thread — enquanto ele roda o registro está de pé
   e, se o thread morrer, o registro cai junto.
2. **Coalescência (debounce 120 ms)**: um burst (ex.: `cargo fmt`, checkout de branch, salvar 20
   arquivos) vira **um** `refresh()`. Teste `burst_de_escritas_vira_uma_atualizacao`: 20 escritas →
   ≤ 3 atualizações.
3. **Filtro de ignoradas**: evento em `.git`, `target`, `node_modules`, `.rex`, `.venv`, `dist`,
   `build` não dispara nada (`is_ignored`, mesma `SKIP_DIRS` do índice — uma fonte só, sem lista
   duplicada). A última componente é testada como **pasta** (o evento de criação da própria pasta
   é ignorado, um arquivo `.gitignore` não é).
4. **Erro do sistema conta como relevante**: overflow de fila significa "evento perdido", e um
   `refresh()` a mais é mais barato que um arquivo alterado que ninguém percebeu.
5. **Queda para polling**: se o sistema negar o registro (raiz inexistente, filesystem de rede,
   container sem inotify) ou o canal desconectar, o vigia **não morre** — passa a sondar
   (`FALLBACK_POLL_MS = 500`). O polling continua existindo e testado; ele deixou de ser o motor
   padrão.

**Consequência:** o tipo `IndexWatcher` passou a morar em `rex_index::watch` (a `handle.rs` só chama
`IndexWatcher::start_native` e cai para `start_polling`); `index.rs` expõe `SKIP_DIRS` (público dentro
do crate) para o filtro usar a mesma lista. `IndexWatcher::engine() -> Engine::{Native, Polling}`
permite à CLI e ao painel **mostrar** o motor em vez de afirmar. Nenhuma API de fora mudou:
`start_watch(ms)` continua igual e `check()` continua igual. 3 unit em `rex_index::watch` (nativo
reindexa, ignora pastas, coalesce, queda para polling, polling ainda funciona) + 3 e2e
(`watch_e2e`: serviço sobe vigia nativo e o índice se atualiza sozinho; turno seguinte não paga a
varredura que o vigia já fez — `index_parsed == 0`; vigia morre quando o último `Arc` cai).

**Custo aceito:** uma dependência nova (`notify`), que traz `inotify`/`kqueue`/`ReadDirectoryChangesW`
por baixo. Para um chassi de harness code é troca justa: o vigia é o componente que fica ligado o
dia todo.

## ADR-020 — Grafo de referências: quem usa quem (F7.7)

**Problema:** o índice sabia **onde** cada símbolo está declarado, não **quem o usa**. Pergunta
corriqueira numa edição — "mudei `retry_after`, o que quebra?" — só era respondida se o modelo
gastasse voltas procurando o nome do símbolo com `search_text` em todo o projeto, e ainda assim
sem saber a distância (usuário direto ou usuário de usuário). O `ContextPlanner` entregava outline e
trechos, nunca impacto.

**Decisão:** extrair referências no **mesmo passe** do parsing (o conteúdo do arquivo já está em
memória — custo marginal zero) e montar o grafo em memória.

1. **Tokenizador léxico com strings e comentários fora** (`tokens`): sem isso, `"fire"` dentro de uma
   string ou `// fire` num comentário virariam "uso de `fire`". Cobre `//`, `#` (Python) e `/* */`,
   e ainda pula literais Rust `'a` (tempo de vida ≠ literal).
2. **Referência ≠ declaração**: só conta se o identificador for **chamada** (`nome(`) ou
   **qualificado** (`.nome`, `::nome`, `->nome`), e o identificador imediatamente depois de palavra
   declarativa (`fn`, `def`, `struct`, `class`, `impl`, `let`, `const`, `type`, …) é descartado. `fn
   foo` declara; `foo()` usa.
3. **Fronteira de identificador**, não substring: `retry_after` não casa com `retry`. Palavras-chave
   (`if`, `return`, `self`, `match`, …) nunca viram referência; `new` **não** está na lista — é nome
   de função legítimo (`Foo::new()` precisa contar).
4. **O grafo ignora referência a nome desconhecido**: só entra o que o índice declara. Isso é o que
   mantém o grafo honesto (sem falso impacto de `println!`/`Vec`).
5. **A própria linha da declaração não é uso** (salvo quando é chamada — `fn` com mesmo nome em
   outro arquivo).
6. **Cache em disco vira v2**: `CachedFile.refs` viaja junto com `symbols`; o que passa na prova de
   `mtime`+tamanho não é re-tokenizado. `CACHE_VERSION` subiu, então cache v1 é descartado e refeito
   uma vez.
7. **`Impact` é o produto**: `impact(symbol, depth) -> { arquivos (path+depth), símbolos, max_depth }`.
   Nível 1 = quem referencia direto; nível 2 = quem usa esses; e assim por diante (DFS com
   `visited`, resistente a ciclo).

**Consequência:** `rex-index` ganhou `refs.rs` (`extract_refs`, `FileRef`, `RefGraph`, `Site`, `Decl`,
`Impact`, `ImpactFile`, `DEFAULT_IMPACT_DEPTH = 2`); `IndexedFile` carrega `refs` e `BuildStats`
conta `refs`; `ContextPlanner` monta a seção `IMPACTO (quem usa o que foi pedido)` com `path (nível N)`
quando o pedido nomeia um símbolo — isso viaja em `messages[0]`, sem gastar volta; `Metrics` ganhou
`anticipated_refs`; `rex index --refs NOME` lista quem referencia e `--impact NOME [--depth N]`
imprime arquivos, símbolos e profundidade. 8 unit em `rex_index::refs` + 3 e2e (`impact_e2e`:
pedido que nomeia símbolo chega com quem o usa; o impacto entra antes da 1ª volta com
`tool_calls == 0`; depois de editar com o vigia ligado o turno seguinte já reflete o novo grafo).

**Nota honesta:** é análise **lexical**, não resolução de nomes. Dois símbolos homônimos em crates
diferentes produzem impacto somado (falso positivo). Resolver isso exige AST real com tipos — o item
6 do backlog. Preferi o falso positivo ao falso negativo: quem lê o bloco sabe que é "provável".

## ADR-021 — Compactação por resumo: a pista sobrevive ao stub (F7.8)

**Problema:** ao cruzar o gatilho de compactação, o resultado de ferramenta virava
`[resultado antigo omitido]` — texto **inteiro** perdido. O modelo então (a) não sabia qual chamada
produziu aquilo, (b) não sabia que a saída trazia `error[E0308]` ou `src/x.rs:12`, e (c) a ação
seguinte previsível era **chamar a mesma ferramenta de novo** — pagando uma volta inteira para
recuperar o que já tinha em mãos. É a raiz medida do "loop caro" (ADR-006/016).

**Decisão:** o stub passa a carregar um **resumo determinístico** do resultado, extraído por regra
léxica (zero LLM, zero custo):

1. **Linhas-âncora** (`rex_budget::summary::anchors`), até `MAX_ANCHORS = 6`, cortadas em 160 chars:
   assinaturas de erro (`error[`, `panicked at`, `FAILED`, `test result:`, `Traceback`, `warning:`…),
   localizações `arquivo:linha` (`-- > a.rs:9:3` e o `a.rs:9: texto` da busca), `exit=` do shell,
   `[web_fetch]`, `[busca truncada`, `[cortado em`, e por fim a **primeira linha** (identidade do
   resultado). Ordem de prioridade: erro → localização → resto; sem repetição.
2. **Resumo da chamada** (`summary::digest`): `nome(path="src/x.rs", limit=40)` — o `nome` vem da
   mensagem `assistant` (`index_calls`), os argumentos saem em ordem **canônica** (`serde_json::Value`
   guarda objeto em `BTreeMap`), então dois argumentos iguais dão o mesmo resumo.
3. **Guarda contra falso positivo**: `has_location` exige `/`, `.` ou `\` à esquerda do `:`, então
   `2024-05-01 12:30:00` e `   42 | fn foo()` **não** viram âncora — só `crates/x/src/lib.rs:1: …`.
4. **O stub diz o que fazer**: `Chame a mesma ferramenta com os mesmos argumentos se precisar do
   texto inteiro.` — e o cache (ADR-016) não devolve esse texto, e o gate de cobertura também não
   (a cobertura é reconstruída após esticar, `live_coverage`): o modelo tem o número da faixa e o
   digest para decidir se vale reabrir.

**Consequência:** `rex-budget` ganhou `summary.rs` (e a dependência `serde_json`) e
`compaction.rs` muda `Compaction` de `{ dropped }` para `{ dropped, anchor_lines }`; `compact_history`
usa o nome+args da chamada; `BudgetMeter::count_compaction(n, anchor_lines)` e `Metrics` ganharam
`compacted_anchors`; `TurnEvent::Compacted` carrega `anchors`, e o painel mostra
`compactação: N resultado(s) estigado(s), M linha(s)-âncora preservada(s)` + `m.compacted_anchors`.
8 unit em `rex_budget::summary` (erro de compilador, `arquivo:linha` de busca, horário não é âncora,
código-fonte sem erro, digest canônico, limite, stub com/sem âncora) + 4 unit em `compaction` +
3 e2e (`compaction_e2e`: o stub chega ao prompt com digest e âncora; `exit=1` sobrevive; sem âncora
o stub diz isso explicitamente).

**Custo aceito:** o stub cresce de ~1 linha para ~9 — mas só **para os estigados**, e a alternativa
era reabrir a ferramenta (custa uma volta inteira de prompt). O ganho é o ponto: compactar deixa de
ser perda de informação.

## ADR-022 — AST real do Rust atras do `SymbolExtractor` (F7.9)

**Problema:** o indice de simbolos era um **scanner de linhas** (`symbols.rs`) para todas as
linguagens. Em Rust isso produz tres erros concretos: (a) o cabecalho de `impl Foo` entrava no
outline como simbolo `Module`; (b) todo `fn` indentado virava `Method`, mesmo dentro de um `fn`;
(c) `fn` dentro de comentario de bloco ou de string raw virava simbolo. E o fim do bloco era
contado por chaves — `{` em literal de string contava.

**Decisao:** `syn` (features `full` + `visit` desnecessaria, `proc-macro2/span-locations`) atras
de um trait pequeno, `SymbolExtractor`, com `langs()` e `extract() -> Option<Vec<Symbol>>`:

1. **`RustAst`** e o extrator de `Lang::Rust`. Percorre `File::items` e emite `struct`/`enum`/
   `trait`/`const`/`static`/`mod`/`fn` (e `TraitItem::Fn` como `Method`), com `line`/`end_line`
   do `span` (1-based, exato) e `signature` = a linha do proprio item.
2. **`impl Foo` nao vira simbolo**: seus itens entram como `Method` — o outline fica so com
   itens nomeaveis.
3. **`doc`** sai dos atributos `#[doc = "..."]` (o que `///` vira no AST).
4. **`Option`, nao resultado**: arquivo que nao compila (`syn::parse_file` falha) devolve `None`
   e `extract_symbols_ex` **cai no scanner lexico** — o indice nunca perde um arquivo, e devolve
   `(Vec<Symbol>, ast: bool)` para marcar de onde veio.
5. **Cache v3**: `CachedFile.ast` / `IndexedFile.ast` guardam a procedencia; `BuildStats.ast_files`
   conta os que tiveram AST. `CACHE_VERSION` subiu para 3 (cache antigo e refeito uma vez).
6. **Observavel**: `rex index` imprime `N fontes (M com AST)`; `IndexStatus.ast_files` vai ao
   painel (`AST: M/N`).

**Por que so Rust:** `syn` e o parser de Rust real e sem custo de build proibitivo. Python/JS
ficam no lexico (funciona e e barato); o trait ja existe, entao cada linguagem ganha o seu
extrator sem tocar em quem consome (`Index::build`, `RefGraph`, `ContextPlanner`).

**Consequencia:** `symbols.rs` ganhou `SymbolExtractor` + `extract_symbols_ex`; `rex-index`
depende de `syn` e `proc-macro2(span-locations)`. 7 unit em `rex_index::ast` + 3 e2e
(`ast_e2e`: `impl` fora do outline, `ast_files` > 0 no indice, e o fallback lexico preserva o
arquivo quando a sintaxe quebra).

## ADR-023 — AST do Python e grafo de referencias por AST (F7.10)

**Problema:** o ADR-022 deixou Python/JS no scanner lexico e o grafo de referencias (ADR-020)
inteiro em heuristica de forma. Duas consequencias medidas:

1. **Falso positivo de homonimo.** `let foo = 1;` (Rust) e `foo = 1` (Python) viravam "uso de
   `foo`" porque a heuristica so olhava a forma `nome(`; e qualquer campo `.x` ou variavel local
   entrava no grafo de impacto, inflando `referencers("x")` e a lista de arquivos afetados.
2. **Python sem AST**: `class`/`def`/decorador/docstring dependiam de indentacao e contagem de
   linhas; docstring de varias linhas virava `doc` truncado e funcao aninhada entrava no outline.

**Decisao:** levar o AST onde o parser e real e barato, e **trocar o extrator de refs por AST
quando houver AST** — mantendo o scanner lexico como fallback (nunca se perde arquivo):

1. **`PyAst`** (`pyast.rs`, `rustpython-parser` 0.4 + `rustpython-ast` com features
   `visitor`/`location`): `Stmt::FunctionDef`/`AsyncFunctionDef`/`ClassDef` + `Constant::Str`
   como docstring; `SymbolKind::Method` dentro de `ClassDef`, `Function` fora; funcao aninhada
   em funcao **nao** entra no outline (so classe/funcao de topo e metodos). Linhas via
   `Ranged::range()` -> `text_size::TextSize` -> `to_u32`, convertidas em offset->linha
   `1-based`. Decorador **nao** e a linha do simbolo.
2. **`pyast::refs`**: `ExprCall`/`ExprAttribute` do visitor; `def`/`class`/atribuicao/local
   nao sao uso. Instanciar classe (`Foo()`) conta como chamada.
3. **`ast::refs` (Rust)**: `syn::visit::Visit` — `ExprCall`, `ExprMethodCall`, `ExprField`,
   `ExprPath` (todos os segmentos qualificados: `Foo::new()` marca `Foo` **e** `new`). Nomes
   ligados por `let`/parametros (`visit_local`/`visit_fn_arg`) sao **locais** e nao viram
   referencia de projeto — e o que mata o falso positivo de homonimo.
4. **`extract_refs` escolhe**: Python usa `pyast::refs`, Rust usa `ast::refs`; parse falhou ->
   scanner lexico. `RefGraph` nao mudou: ganha precisao de graca.
5. **Cache v4**: `CACHE_VERSION = 4` (o que os parsers novos extraem substitui o que o lexico
   gravou).

**Custo:** `rustpython-parser` traz `malachite` (bigint) — aceitavel no crate de indice, que
roda uma vez por arquivo alterado e guarda o resultado em cache. O fallback lexico continua
testado e ativo para sintaxe invalida.

**Consequencia:** `symbols.rs::ast_extractor` mapeia `Lang::Python => PyAst`;
`rex-index` depende de `rustpython-parser`/`rustpython-ast`; 9 unit em `rex_index::pyast` +
4 unit de refs por AST em `rex_index::ast`; `ast_e2e` ganhou o caso Python (AST marca, `class`
e metodos saem certos).

## ADR-024 — Historico e sessoes em `.rex/sessions/<id>.jsonl` (F7.11)

**Problema:** cada turno era **isolado**. Tres consequencias praticas: (a) a janela nao
relembrava o pedido anterior — o usuario repetia contexto e o modelo gastava voltas
redescobrindo o que ja tinha sido feito; (b) nao havia **auditoria**: depois do turno, o que
foi lido, escrito e por que parou desaparecia com o processo; (c) um turno interrompido por teto
ou cancelamento nao deixava rastro nenhum.

**Decisao:** um arquivo **append-only** por sessao, uma linha JSON por evento, com `kind` como
discriminante — mesma forma dos `TurnEvent` que a janela ja consome, e mesma regra de ouro dos
caches do chassi (ADR-016/018): **escrita e otimizacao, nunca correcao**.

1. **`rex-session` (crate novo, sem dependencia de rede/shell).** `Line`: `Header{version,id,
   created_ms,workspace,model}`, `Turn{n}`, `User{text}`, `Tool{round,name,target,chars,blocked,
   action}`, `Answer{text}`, `Stop{reason,rounds,tokens}`. `Session::open` cria o `Header` quando
   o arquivo nao existe e **renumera do disco** (`max(Turn)+1`) — duas alcas da mesma sessao (a
   casca e o agente) nao colidem; `begin_turn`, `tool`, `end_turn`.
2. **Retomada e resumo, nao replay.** `resume_text(path, turns, max_chars)` devolve os ultimos
   `turns` turnos **fechados** (os que tem `Stop`) em ordem cronologica: pedido, resposta, parada,
   voltas, tokens e os arquivos tocados. **Resultado de ferramenta nao volta**: o disco mudou
   desde entao e o harness rele do disco, nao do log (mesma logica do ADR-021). O bloco entra no
   prompt como `=== HISTORICO DA SESSAO (turnos anteriores, resumo) ===` e o tamanho que ocupou
   fica em `Metrics.resumed_chars`.
3. **O fechamento e garantido por wrapper.** `Agent::run_turn` virou `begin_turn` -> `run_loop`
   -> `end_turn`, entao **toda** saida (conclusao, teto, erro do modelo, cancelamento) grava
   `Answer`+`Stop`; o `run_loop` anterior ficou intacto. Falha de escrita e ignorada.
4. **Uma sessao por janela.** `TurnService` guarda o id corrente (`session_id`, `new_session`),
   `session_for_turn` abre a corrente ou a mais recente do workspace e injeta no agente.
   `TurnReport.session` devolve o id que a janela mostra; `sessions_enabled=false`
   (`REX_SESSIONS=off`) desliga tudo e devolve `None`.
5. **`.rex/sessions` ja esta em `SKIP_DIRS`** do indice e no `.gitignore` (`**/.rex/`) — o
   historico nao entra no proprio indice nem na contagem de arquivos.
6. **CLI**: `rex turn --session new|ID` (sem flag continua a mais recente), e
   `rex sessions [--show ID] [--resume ID]` lista (mais recente primeiro) e imprime o historico
   em texto.

**Custo:** um `writeln!` append por evento (abertura+fechamento por linha, ~4 linhas por volta) e
a leitura do `.jsonl` no inicio do turno para montar o resumo. Aceitavel: o arquivo e local,
sequencial e linear no numero de turnos — e so e lido quando a sessao e retomada.

**Consequencia:** `REX/crates/rex-session` com 8 unit (round-trip, renumeracao, retomada so de
turnos fechados, `list`/`latest`, JSONL corrompido tolerado, `clip` em fronteira de char,
escrita em caminho invalido sem panico); `rex-service/tests/session_e2e.rs` com 4 e2e (turno
grava e o seguinte recebe a retomada, sessao nova nao herda, historico desligado nao escreve,
cancelamento fecha o turno com `cancelled`); `Metrics.resumed_chars` e `TurnReport.session` no
contrato da janela.

## ADR-025 — Diff de arquivos e aprovacao humana de acao destrutiva (F7.12)

**Problema:** duas lacunas de confianca numa casca que executa comandos e escreve no disco:

1. o modelo escrevia sem que ninguem visse **o que** mudou. O resultado de `write_file` era
   `escrito x.rs (N chars)` — nem o modelo nem a janela tinham o diff;
2. um `rm -rf`, um `git reset --hard` ou um `git push --force` rodava direto. Numa janela
   grafica entregue a um usuario isso e inaceitavel — a decisao de risco nao pode ser do modelo.

**Decisao:** o harness **decide o risco** (local, deterministico) e **pede a resposta humana**
por uma porta. Tres pecas novas, sem LLM e sem `unsafe`:

1. **`rex_tools::guard` — classificacao de risco.** `classify(cmd) -> Risk::{Safe,
   Destructive(motivo)}`. Tokeniza em minusculas **descartando o conteudo entre aspas** (`echo
   "rm -rf /"` nao e um `rm`), separa em segmentos por `&&`/`||`/`;`/`|`/`&` e examina **so o
   primeiro token** de cada segmento (`echo rm -rf x` nao e destrutivo). Regras: `rm` recursivo
   ou com glob/`~`; `del`/`erase` `/s`/`/q`/glob; `rmdir`/`rd` `/s`; `Remove-Item` `-Recurse`/
   `-Force`; `format`/`mkfs`/`dd of=`; `shutdown`/`reboot`; `git reset --hard`, `git clean -f`,
   `git push --force` (mas **nao** `--force-with-lease`), `git push -f`; `chmod`/`chown`
   recursivo na raiz; `DROP TABLE`/`TRUNCATE` soltos; fork bomb. Postura: **falso positivo e
   aceitavel, falso negativo nao e**.
2. **`rex_tools::gate::Gate` — a ponte politca->decisao.** `ApprovalMode::{Off, Destructive,
   Always}` (`REX_APPROVAL=off|destructive|always`, default `Destructive`); `check_command(cmd)`
   consulta o guard e `check_write(tool, path, diff)` pede no modo `Always`. Sem `Approver`
   conectado a acao **nao roda** e o texto explica ao modelo como permitir. Cada pedido recebe
   id `ap-N` e vem com `summary` legivel + `detail` (o comando ou o diff).
3. **`rex_tools::diff` — diff unificado proprio.** `unified(path, before, after, ctx)` com
   cabecalho `--- a/<path>` / `+++ b/<path>`, hunks `@@ -a,b +c,d @@`, igualdade por linha,
   e `preview(...)` que corta em `max_chars` numa fronteira de linha (nunca no meio de um
   `@@`). `write_file`/`edit_file` devolvem `ToolOutput.diff = Some(diff_unificado)` e o texto
   que vai para o modelo passa a **incluir** esse diff — o modelo enxerga o que acabou de mudar
   (antes so tinha a contagem de chars).
4. **`rex_service::approval::ApprovalDesk` — aprovador de producao.** Clonavel, estado atras de
   `Mutex`: `approve(req)` registra o pedido num `Condvar`, chama o **aviso** (se houver) e
   **bloqueia a thread do turno** ate `respond(id, allow)` ou o prazo (`APPROVAL_TIMEOUT`).
   Prazo vencido ou pedido abandonado = **Deny** (nunca Allow por omissao). `deny_all()` derruba
   todos os pendentes — o `TurnService::cancel()` chama isso, entao "parar" tambem solta o
   gate e nao espera o prazo. `set_timeout`/`set_notify` sao configuraveis (testes usam prazo
   zero = "ninguem responde").
5. **Ligacao no turno e na janela.** `TurnEvent::ApprovalRequested { id, what, summary, detail }`
   (campo `what` porque `kind` ja e o discriminante da tag) e emitido pelo aviso da mesa;
   `TurnService::respond_approval(id, allow)` e o comando Tauri `respond_approval`; o agente
   passa a receber o `Gate` no `ToolContext` (`with_gate`). Acao barrada volta com
   `approval_denied = true`, `action = false` (nao mudou o disco: **nao** conta para a maratona
   de leitura) e o texto `APROVACAO NEGADA pelo usuario: ...` / `APROVACAO NECESSARIA e nenhum
   aprovador esta conectado: ...` — o modelo sabe que a acao nao aconteceu e por que.
   `batch` propaga `approval_denied` e concatena os diffs das escritas.
   No front, `index.html` ganhou `<section id="approval">` (resumo + `<pre>` do diff/comando +
   botao Permitir/Negar) e o `main.js` mostra `APROVAÇÃO PEDIDA: <summary>` no stream; o
   `contract_ui.rs` cobre a variante nova (senão o switch do JS ficaria sem case).

**Custo:** zero no caminho comum — o guard so roda quando `run_command`/`write_file`/`edit_file`
e um comando destrutivo/escrita em modo `Always` bloqueia de proposito (e por tempo limitado).
O diff e O(linhas) e so existe nas escritas.

**Consequencia:** 9 unit em `rex_tools::guard`, 5 em `rex_tools::gate`, 5 em `rex_tools::diff`,
5 em `rex_service::approval`, `REX_APPROVAL` em `RexConfig`, e
`rex-service/tests/approval_e2e.rs` com **7 e2e**: ninguem responde no prazo (equivalente a
"sem janela") e o comando nao roda com o modelo informado; `Allow` executa; `Deny` nao
executa; `always` pede escrita com o diff; `write`/`edit` devolvem o diff ao modelo; `off`
desliga tudo; cancelar nega os pendentes em vez de esperar o prazo. Total do workspace
depois desta fase: **237 testes, 0 falhas, exit 0**.

## ADR-026 — Empacotamento reproduzivel e versao unica

**Contexto:** `cargo tauri dev` funcionava, mas nao havia receita de build: o
`tauri.conf.json` nao tinha metadados de instalador, faltava `.icns` (macOS exige),
a versao vivia em tres lugares (workspace, `rex-desktop/Cargo.toml`, `tauri.conf.json`) e
a CLI nao respondia `--version`.

**Decisao:**
1. **Versao unica** — `REX/Cargo.toml -> [workspace.package].version` e a fonte; o
   `tauri.conf.json` repete o valor e um **teste de contrato** (`crates/rex-cli/tests/
   version_contract.rs`, 6 testes) falha se divergirem. Sem isso um `0.1.0` esquecido
   gera instalador com versao errada e ninguem ve.
2. **Metadados de bundle** no `tauri.conf.json`: `publisher`, `copyright`, `category`
   (`DeveloperTool`), `shortDescription`, `longDescription`, `licenseFile` (`../../LICENSE`,
   MIT). Onde a plataforma pede o que so ela entende, um arquivo por SO:
   `tauri.windows.conf.json` (`nsis.installMode = currentUser`, `startMenuFolder = REX`,
   sem elevacao) e `tauri.macos.conf.json` (`minimumSystemVersion = 10.15`). O Tauri
   mescla o arquivo da plataforma sozinho — nao ha `if` de SO em lugar nenhum.
3. **Icones** — `icons/make-icons.ps1` gera PNG 32/64/128/256/512, `128x128@2x.png`,
   `icon.ico` (ICO montado a mao, sem dependencia) e agora tambem `icon.icns`: o `.icns`
   e um container de chunks (`ic07`=128, `ic08`=256, `ic09`=512, `ic10`=1024) e o script
   monta os chunks com os PNGs que ja gerou — nenhum `iconutil`/Xcode necessario para
   gerar o arquivo. `bundle.icon` lista os quatro que o Tauri exige por SO.
4. **Script** `scripts/package.ps1` (ADR: nada reinventa o build): confere versao e
   icones **antes** de compilar (o build so falharia depois de minutos), roda
   `cargo build --release -p rex-cli` (sempre) e, com `-Bundle`, `cargo tauri build --ci`;
   no fim lista os artefatos com tamanho. `-Target` repassa para cross-compile.
5. **CLI** — `rex --version` imprime versao + plataforma (`env!("CARGO_PKG_VERSION")` +
   `std::env::consts::OS/ARCH`) e `rex --help` passa a listar `--version`; ambos saem 0.
   Subcomando desconhecido continua saindo 2.

**Custo:** zero em tempo de execucao. O teste de contrato le tres arquivos de texto.

**Consequencia:** `crates/rex-cli/tests/version_contract.rs` (**6 testes**: versao da CLI,
versao do app Tauri, icones existem e cobrem `.icns`/`.ico`, metadados preenchidos e
`LICENSE` MIT, configs por plataforma sao JSON valido, script chama cargo/tauri e confere
versao) + 3 unit da CLI (`--version` sai 0 e traz a versao do crate, `--help` traz versao
e todos os subcomandos). Total do workspace depois desta fase: **246 testes, 0 falhas**.

**Nao feito (de proposito):** assinatura de codigo (`codesign`/Authenticode) e updater —
precisam de certificado e de servidor de release; o `tauri.conf.json` nao declara
`updater` e o script nao finge assinar.

---

## ADR-027 — Multi-agente: rodadas + canal tipado (F7.13)

**Contexto:** o item 8 do backlog pedia o `team`/`bus` do harness Python. O chassi
ja tinha tudo o que a equipe precisa (turno, orcamento, cobertura, indice, gate de
aprovacao, sessoes), mas **um agente so**: nao havia como dois papeis (quem faz,
quem revisa) trocarem mensagem, e o handoff ficava na cabeca do usuario.

**Decisao:**

1. **O canal mora em `rex-core`** (`bus.rs`), nao em `rex-team`: e uma estrutura
   pura (`Channel` com cursor de leitura por participante + `Bus` com `Mutex`) e
   precisa atravessar a fronteira do crate — o handler de `send_message` roda
   *dentro* do turno de um agente, no mesmo estado que a orquestracao le. Um canal
   fora de `rex-core` obrigaria `rex-tools` a depender de `rex-team` (inversao).
2. **Mensagem e tipada** (`MessageKind`: `note`/`handoff`/`ask`/`done`), com
   `parse()` tolerante (rotulo desconhecido cai em `note` — o canal nunca rejeita
   mensagem por causa do rotulo). `BusMessage.line()` sai como
   `#3 dev -> revisor [handoff]: ...`, formato que o prompt e o transcript usam.
3. **Cursor por participante**: `drain` de um nao rouba a mensagem do colega;
   `register(name, start_after = last_id)` impede que um participante recem-chegado
   seja inundado com o historico antigo. Remetente nunca recebe a propria mensagem
   coletiva.
4. **As ferramentas de canal sao opcionais** — `send_message`/`read_messages` so
   aparecem no esquema quando o `ToolContext` carrega um `Member` (`member: Option<Member>`).
   Um agente sozinho continua com o contrato de sempre: `tool_specs()` devolve as
   specs sem canal. Quem decide e o `Agent` (`tool_specs_for(member.is_some())`),
   nao um `if` no prompt.
5. **A equipe e orquestrada por RODADAS** (`rex-team/src/team.rs`), nao por
   mensagens em fila: rodada 1 todos recebem a tarefa (`task_prompt`); rodadas
   seguintes so quem tem mensagem nao lida (`inbox_prompt`). A equipe fecha quando
   ninguem tem nada pendente (`completed`) — ou no teto pedido (`max_rounds`), no
   teto de seguranca (`round_ceiling`, 24) ou por estagnacao (`team_stagnated`).
6. **Progresso de equipe exclui o canal**: trocar recado **nao** e progresso.
   `Metrics.channel_calls` conta `send_message`/`read_messages` e a equipe so
   conta `tool_calls - channel_calls` (menos os bloqueados) — sem isso dois agentes
   educados ficam se elogiando ate o teto (era o ping-pong infinito do Python).
7. **Memoria por agente entre rodadas** (`Agent.history`: pares user/assistant,
   cortados em `MAX_AGENT_HISTORY = 40` em blocos, nunca comecando em `assistant`)
   + contrato do canal no prompt (`Agent.extra_prompt`, `team_system_prompt`).
   Sem isso a rodada 3 nao lembra o que a rodada 1 decidiu.

**Custo:** o canal e `O(mensagens)`; a memoria por agente e o proprio historico do
LLM (custo real de token), limitada a 40 mensagens.

**Consequencia:** `rex-core::bus` (10 unit de canal), `rex-tools::bus` (handlers +
teste de "sem canal responde indisponivel"), `rex-team` (**7 unit**: conversa que
fecha no silencio, teto pedido, teto de seguranca, estagnacao por ping-pong,
metricas somadas, validacao, prompt do canal) e a CLI `rex team`. O item 8 do
backlog fecha e o chassi passa a ter uma equipe de papeis, nao so um agente.

---

## ADR-028 - `.env` de verdade: o REX le o arquivo, nao so o ambiente

**Contexto:** `REX/.env` existia com `OPENROUTER_API_KEY` e
`MODEL=inclusionai/ling-3.0-flash`, mas **nada no binario abria esse arquivo**. Todo o
codigo lia `std::env::var` direto (`config.rs`, `openrouter.rs`), entao quem rodava
`rex turn` sem exportar as variaveis recebia:

```text
erro do modelo: llm: defina REX_API_KEY (ou OPENROUTER_API_KEY) para chamar o modelo
```

Nao era erro de chave nem de modelo: era arquivo nunca lido. O harness Python tinha
`load_dotenv()` (`mini_code.py`) e `dotenv_values` (`config.py`); a reescrita em Rust
perdeu essa peca e ninguem percebeu, porque o `.env` tambem estava exportado no shell
da maquina.

**Decisao:**

1. **`rex_core::dotenv`** - carregador proprio, **sem dependencia externa** (mesmo
   espirito de `keys.rs`: o parser de `.env` e ~150 linhas e evita puxar `dotenvy` +
   `regex` + arvore de crates nova para algo que cabe num arquivo). `parse(text)` e
   puro (testavel sem `set_var`, que e global e suja os testes irmaos).
2. **Precedencia: ambiente real > `.env` > default do codigo.** O loader nunca
   sobrescreve variavel ja definida. Inverter isso quebraria CI e `REX_MODEL=x rex turn`.
3. **Ponto unico de carga:** `RexConfig::with_env()` chama `dotenv::load_for(&workspace)`
   antes de ler qualquer chave. CLI (`cmd_*`) e o app Tauri (`run()`) passam os dois por
   ali, entao nao existe caminho que esqueca de carregar. `OpenRouterClient::from_env()`
   tambem chama (e idempotente) para o caso de uso isolado em teste.
4. **Onde procura:** pasta do workspace, diretorio atual e pasta do executavel, subindo
   ate 6 ancestrais e parando no `.env` mais proximo de cada cadeia. E isso que faz
   `cargo run -p rex-cli` (cwd em `REX/` ou em `crates/rex-cli`) achar o mesmo arquivo.
5. **Nomes do harness Python sao aceitos como alias:** `MODEL` vale quando `REX_MODEL`
   nao existe, e `OPENROUTER_BASE_URL` quando `REX_BASE_URL` nao existe. Assim o `.env`
   antigo continua servindo sem renomear nada (`REX_*` continua tendo prioridade).
6. **Sintaxe tolerante:** `export K=V`, aspas simples (literal) e duplas (com `\n`,
   `\t`, `\\`), comentario de fim de linha **so depois de espaco** (`#` dentro de chave
   de API nao corta o valor), CRLF e BOM (arquivo salvo no Notepad), valor vazio tratado
   como "nao definido".

**Custo:** um `read_to_string` + parse no primeiro `with_env()` de cada caminho; as
chamadas seguintes viram so um `stat` (os arquivos carregados ficam num `Mutex` estatico).

**Consequencia:** `crates/rex-core/src/dotenv.rs` (**7 unit**: parse de comentario,
aspas/`export`, CRLF+BOM+`#` no valor, linha invalida, `=` dentro do valor, alias,
`load_for` subindo ancestrais + idempotencia) e `crates/rex-core/tests/env_contract.rs`
(**4 testes de contrato**: `.env` do workspace chega ao config, ambiente real vence o
`.env`, descoberta a partir de subpasta, `MODEL` como alias). Os testes usam chaves
proprias e uma trava (`ENV_LOCK`) porque `std::env` e global ao processo - sem ela dois
testes disputando `REX_TURN_CEILING` alternam entre verde e vermelho.

**Nao feito (de proposito):** expansao de `${VAR}` dentro do `.env` (nao era usada) e
`dotenv` como dependencia (o parser cabe no core).

---

## ADR-029 - A equipe na casca: `run_team` no servico, eventos proprios, um trabalho por vez

**Contexto:** o `rex-team` existia (ADR-027) mas so a CLI (`rex team`) o alcancava.
A janela continuava com um agente so, e o painel nao tinha como mostrar quem falou o
que. Expor a equipe "na casca" levanta tres perguntas que nao estavam decididas:
como o progresso de N participantes chega ao stream de eventos (que era `TurnEvent` do
turno simples), como a sessao de cada participante e gravada, e como o servico continua
a garantir "um trabalho por vez".

**Decisao:**

1. **Eventos proprios, nao um campo opcional.** `TurnEvent` ganhou `TeamRound { round,
   active }`, `TeamMessage { id, from, to, msg_kind, chars }` e `TeamAgent { agent,
   inner: Box<TurnEvent> }`. O nome `agent`/`msg_kind` e obrigatorio: `TurnEvent` e
   `#[serde(tag = "kind")]`, entao um campo `kind` colidiria com o discriminante (foi o
   erro que apareceu — renomeei para `msg_kind` e o teste de contrato confirmou).
   `TeamAgent` **embrulha** o evento do agente em vez de duplica-lo: o front ja sabe
   tratar `RoundStarted`/`ToolCalled`/`ToolDone`, e aqui so aprende um prefixo
   `[dev] ...`. Nada de schema paralelo.
2. **A orquestracao continua em `rex-team`.** `rex-service::team` e adaptacao pura:
   `LlmSource` (sem nome) vira `LlmFactory`, o `ToolContext` leva o gate de aprovacao
   (ADR-025), o indice vivo e o cancelamento, e o `Team` recebe `with_observer` e
   `with_session_base`. O servico nao reimplementa rodada nem teto.
3. **Aprovacao vale para a equipe.** O `tool_context()` e o mesmo do turno simples (com
   o `ApprovalDesk` no gate), e o aviso de aprovacao cai no mesmo stream: comando
   destrutivo de **qualquer** participante espera a janela responder.
4. **Um `.jsonl` por participante, sob a sessao da janela**: `with_session_base(
   "<sessao>-equipe")` faz cada papel gravar `<base>-<nome>.jsonl`. Assim a auditoria da
   equipe nao se mistura com a do turno simples e o `rex sessions` continua listando
   cada um. `TeamReport.session` devolve a base.
5. **"Um trabalho por vez" inclui a equipe**: `run_team` usa a MESMA `AtomicBool`
   `running` do `run_turn` (`swap(true)`), e `cancel()` (o botao parar) vale para todos
   os participantes porque a flag de cancelamento e compartilhada. `spawn_team` roda em
   thread propria, como `spawn_turn`.
6. **`TeamReport` e o contrato da janela** (`task`, `rounds`, `stop`, `transcript`,
   `answers` com parada por agente, `roster`, `turns`, tokens, `session`, `events`).
   O `transcript` vem pronto de `TeamResult::transcript()` — o front nao recompõe texto.

**Custo:** nenhum no turno simples (variantes novas so sao emitidas quando ha equipe);
na equipe, o custo e o do `rex-team` mais um clone de `TurnEvent` por evento de agente
para o embrulho `TeamAgent` (eventos sao pequenos: nomes e contadores).

**Consequencia:** `crates/rex-service/src/team.rs` (adaptacao), `lib.rs` exportando
`TeamReport`/`AgentAnswer`, `rex-agent::events` com as tres variantes, `apps/ui` com o
botao `Equipe`, `case` para os tres eventos e o `main.js` desabilitando o botao durante
o trabalho; comando Tauri `run_team`. Testes: `contract_ui` cobre os campos novos
(`ev.msg_kind`, `ev.active`, `ev.inner`, `report.stop`/`report.answers`/`report.roster`)
e `crates/rex-service/tests/team_service_e2e.rs` (**5 e2e**: stream com
`TeamRound`/`TeamMessage`/`TeamAgent`, recusa com trabalho em andamento, sessao por
participante no disco, evento nomeado por agente, equipe silenciosa fecha em 1 rodada).
**294 testes no workspace, 0 falhas.**

---

## ADR-030 - Fechar o laco da janela: seletor de sessoes, papeis e rodadas

**Contexto:** o chassi tinha tudo que a janela precisava **por dentro** — historico de
sessoes (ADR-024), equipe (ADR-027/029), aprovacao (ADR-025) — mas a janela era um
formulario de uma linha: um pedido, sem escolher sessao, sem escolher quem participa da
equipe e sem limite de rodadas. O `PLAN.md` listava isso como pendencia de acabamento.

**Decisao:**

1. **Seletor de sessoes (`SessionInfo`) na janela.** `TurnService::sessions()` devolve
   `rex_session::list(&workspace)` (mais recente primeiro) e devolve **lista vazia** quando
   `sessions_enabled` esta desligado. Isso importa: um seletor que nao grava seria pior
   que ausencia de seletor — a janela some com ele em vez de mentir. `new_session` ganhou
   a mesma guarda (antes so `session_for_turn` checava), porque escolher sessao com o
   historico desligado criava um id que nunca ia para o disco.
2. **Seletor de papeis (`RoleInfo`) e rodadas.** `TurnService::roster_info()` +
   `roster_specs(Option<&[String]>)`: o front manda **nomes** (checkbox), o Rust resolve
   para `TeamSpec`. Nome desconhecido e `Err` (nao cai calado na equipe padrao — a janela
   precisa saber que errou); duplicata em caixa diferente e ignorada; **a ordem enviada e
   preservada**, porque e a ordem que decide quem fala primeiro na rodada 1 (a mesma
   regra do ADR-027). `maxRounds` viaja no mesmo comando `run_team`.
3. **Respostas por papel em painel proprio.** O `TeamReport.answers` ja existia, mas o
   front so mostrava o transcript no stream. Agora cada participante tem um cartao
   (nome, resposta, motivo de parada) — o transcript fica no stream para auditoria.
4. **Comandos Tauri diretos, sem estado no front**: `sessions`, `session_id`,
   `new_session`, `roster`. O front nao invente ids nem guarda a verdade: le do servico.
5. **Contrato pelo JS real**, nao por copia: `contract_ui.rs` ganhou
   `seletor_de_sessoes_bate_com_o_json_do_historico` (`sess.*` contra `SessionInfo`) e
   `seletor_de_papeis_bate_com_o_json_do_roster` (`role.*` contra `RoleInfo`), no mesmo
   mecanismo dos campos `ev.`/`m.`/`st.`/`report.`/`team.`.

**Custo:** nulo no turno (nenhuma chamada nova no caminho critico); a janela faz uma
consulta a mais por abertura/refresh do seletor (`read_dir` de `.rex/sessions`).

---

## ADR-031 - Isolacao de ambiente nos testes (bug de testabilidade)

**Problema:** `crates/rex-core/tests/env_contract.rs` passava ou falhava conforme a ordem
dos testes (`test result: FAILED`, com `REX_TURN_CEILING` valendo `64` em vez de `7`).
Causa: `RexConfig::with_env()` carrega o `.env` tambem a partir do **diretorio atual**
(`cargo test` roda em `REX/crates/rex-core`), sobe ate `REX/.env` — o `.env` do
desenvolvedor, que define `REX_TURN_CEILING=64` — e o `set_var` deixa isso no `std::env`
do processo. Como **ambiente real vence `.env`**, o `=7` gravado no tmpdir perdia para a
variavel ja cravada no processo.

Nao era bug de produto: em producao a precedencia (ambiente > `.env` > default) e a
documentada. Era um teste **nao hermetico** — lia `std::env` global que outro teste
(e o proprio `with_env`, no workspace do dev) acabou de sujar.

**Decisao:** todo teste que mexe no ambiente isola a janela com um *guard* RAII que
salva os valores atuais, remove o que atrapalha, roda o corpo e restaura tudo no `drop`.

**Custo:** ~40 linhas de codigo de teste; zero em producao.

**Consequencia:** o teste de config deixa de depender do ambiente de quem roda e do
`.env` de quem clona o repo. Prova: `cargo test -p rex-core --test env_contract` rodado
10x seguidas, 10/10 com `4 passed`. Suite completa: **301 passed, 38 suites, 0 falhas,
0 warnings**.

**Regra que passa a valer:** teste que le `std::env`/`.env` e teste global — ou isola a
janela com guard, ou nao deveria existir.

**Consequencia:** `rex-service::service` (`sessions`, guarda em `new_session`),
`rex-service::team` (`RoleInfo`, `roster_info`, `roster_specs`), 4 comandos Tauri,
`apps/ui` com seletor de sessao + checklist de papeis + campo de rodadas + cartoes de
resposta por papel, e dois testes de contrato novos. **301 testes no workspace,
38 suites, 0 falhas.**


---

## ADR-032 — AST do JS/TS com `tree-sitter` (fecha a excecao do ADR-023)

**Contexto.** O ADR-023 fechou Rust e Python com AST e anotou a excecao: JS/TS ficava no
scanner lexico. O custo aparecia em tres pontos concretos: `const f = () => ...` virava
`Const` (o lexico olhava forma, nao semantica), `function` aninhada em `function` entrava no
outline, e as referencias vinham de "parece chamada" — `obj.calcula()` e `new Foo()` sao
coincidencia de forma, e um `echo` de string com `alvo()` contava como uso.

**Decisao.** `tree-sitter` + `tree-sitter-typescript` (que embute a gramatica de JS) como
dependencia do `rex-index`; `jsast.rs` implementa `SymbolExtractor` para `Lang::JsTs`
e expoe `refs()`. Gramaticas sao C compilado pelo `cc` no build do crate (nao ha runtime
externo, nao ha binario baixado, funciona offline e no Windows).

**Pontos do desenho.**

- **Gramatica por extensao**: `.tsx`/`.jsx` -> `TSX`, `.ts`/`.mts`/`.cts` -> `TS`,
  `.js/.mjs/.cjs/.jsx` -> `JavaScript`. `interface X` em `.js` nao faz parse — e o
  comportamento correto (TS em arquivo `.js` e erro de sintaxe) e cai no lexico.
- **Simbolo**: `function_declaration`, `generator_function_declaration`, `method_definition`,
  `class_declaration`, `abstract_class_declaration`, `interface_declaration` (`→ Trait`),
  `enum_declaration` (`→ Enum`), `type_alias_declaration` (`→ Const`),
  `lexical_declaration`/`variable_declaration` **so** quando o inicializador e arrow
  function ou function expression (`→ Function`); nome por `variable_declarator.name`.
- **Aninhamento**: `walk` so entra em `class_body` (`in_class = true`) e nos corpos de
  declaracao de topo. Corpo de funcao **nao** e percorrido — funcao dentro de funcao nao
  entra no outline (o lexico entrava).
- **Linha**: `node.start_position().row + 1` (o no ja comeca no `function`/`class`, entao o
  decorador ou o `export` nao deslocam a linha); `end_line` pelo fim do no.
- **Doc**: comentario irmao imediatamente anterior (`comment`), subindo para o
  `export_statement` pai quando o simbolo esta dentro de um `export`; `/** ... */` tem o
  miolo limpo de `*`. **Tags `@param`/`@returns` saem**: `doc` responde "o que e isto",
  nao carrega o contrato (o contrato e o tipo).
- **Referencias**: `call_expression` (callee = `identifier` -> chamada; `member_expression` ->
  ultimo nome do objeto chamado), `member_expression` (acesso qualificado, `call = false`),
  `new_expression` (`new Foo()` -> chamada a `Foo`). O caminhador desce em todas as
  expressoes, **exceto** `comment` e `string` — literal nenhum gera referencia (mas
  `template_string` e' desmontada: `${expr}` volta a ser expressao, e `alvo()` dentro de
  crase conta).
- **Sintaxe quebrada**: `parse` com `root_node().has_error()` devolve `None` — o chamador
  (`extract_symbols_ex` / `extract_refs`) cai no scanner lexico. O arquivo **nunca** sai do indice.
- **Cache**: `CACHE_VERSION` 4 -> 5. Simbolos e referencias de JS mudam de forma, entao o que
  o lexico gravou antes nao serve; o cache e descartado uma vez e refeito.

**Consequencia.** `Lang::JsTs` sai da coluna "lexico" do `ADR-023`; Go e Java continuam la
(`is_source_file` e o scanner cobrem). `RefGraph`/`Impact` passam a ver chamada real em
JS/TS sem mudar de API (`impact("simbolo", n)` idem). **317 testes no workspace, 0 falhas**
(era 301): +11 unit em `rex_index::jsast`, +5 e2e em `js_ast_e2e`, e os 2 asserts que diziam
"js ainda e lexico" foram invertidos para afirmar o AST.

---

## ADR-033 — AST de Go e Java: cobertura total das linguagens do indice

**Contexto.** Os ADR-022 (Rust), 024 (Python) e 032 (JS/TS) deixaram Go e Java como a ultima
excecao: `Lang::Go` e `Lang::Java` existiam, tinham scanner lexico por linha e o `RefGraph`
os tratava por tokenizacao. O lexico acerta `func`/`class` na maioria dos casos e erra em
quatro pontos: metodo de Go confundido com funcao quando o receptor quebra linha,
`type X struct` vs `type X interface` decidido por substring, funcao anonima (`func() {}`)
entrando como se fosse de topo, e linha/fim por contagem de chaves.

**Decisao.** `crates/rex-index/src/gojava.rs` implementa `SymbolExtractor` para `Lang::Go` e
`Lang::Java` com `tree-sitter` (as mesmas 0.23/0.25 do ADR-032, gramaticas `tree-sitter-go`
e `tree-sitter-java` compiladas no build). A escolha da gramatica e' por extensao:

- `.go` -> Go;
- `.java` -> Java;
- `.kt` (que `Lang::from_path` mapeia para `Lang::Java`) **nao** tem gramatica aqui: o
  `extract` devolve `None` e o arquivo cai no lexico de proposito — Kotlin nao e' Java.

**Simbolos.** Go: `function_declaration` -> Function, `method_declaration` -> Method,
`type_spec` cujo tipo e' `struct_type` -> Struct, `interface_type` -> Trait; o alias de
tipo (`type Id = string`) -> Trait tambem (o lexico fazia o mesmo). Java: `class_declaration`
e `record_declaration` -> Class, `interface_declaration` -> Trait, `enum_declaration` ->
Enum, `method_declaration` -> Method, `constructor_declaration` -> Method. Classe
aninhada entra; classe **local** (declarada dentro de um corpo de metodo) nao — o
`Collector` so desce em `class_body`/`interface_body`/`enum_body`/`record_declaration_body`
e em corpos de topo, nunca em `block`.

**Linha e doc.** Linha/fim pelo `start_position`/`end_position` (o `end_position` na coluna 0
da linha seguinte e' recuado, mesma regra do `jsast`). `@Override` e o `public` do Java nao
deslocam a linha: o no do metodo ja comeca no `public`, e a anotacao fica no no irmao
anterior. `doc` vem do comentario imediatamente acima (`//` em Go, `/** */` ou `//` em Java),
subindo para o `modifiers`/`annotation` pai; linhas que comecam com `@` saem (a tag e'
contrato, nao descricao).

**Referencias.** `call_expression` em Go (callee = identificador ou ultimo segmento de
`selector_expression`) e `method_invocation`/`object_creation_expression` em Java; acesso
qualificado (`selector_expression`, `field_access`) entra como `call = false`. Comentario e
string sao nos proprios e nao passam pelo caminhador.

**Queda.** `root_node().has_error()` -> `None` -> scanner lexico. `.kt` e arquivo quebrado
mantem o arquivo no indice.

**Cache.** `CACHE_VERSION` 5 -> 6 (simbolos e referencias de Go/Java mudam de forma).

**Consequencia.** Todas as linguagens que `is_source_file` declara como fonte tem caminho de
AST: Rust (`syn`), Python (`rustpython-parser`), JS/TS, Go e Java (`tree-sitter`). A partir
daqui "lexico" so acontece por sintaxe invalida ou extensao sem gramatica — nao por lacuna.
**338 testes no workspace, 0 falhas** (era 317): +16 unit em `rex_index::gojava` e +5 e2e em
`gojava_ast_e2e`; os asserts que diziam "go ainda e lexico" foram invertidos.

## ADR-034 — `rex doctor` e o plano de acao por marcador de build (F7.17)

**Problema.** Saber se o chassi estava pronto exigia cinco comandos: a chave do modelo estava
no `.env` (e `rex turn` falhava com erro de rede se ela faltasse), o motor do vigia so
aparecia em `rex index --watch`, o AST por linguagem so saia de `metrics` de um turno, e o
`actionplan` (ADR-014) so conhecia `Cargo.toml`, `package.json` e Python — pedido de escrita
em projeto Go/Java ficava sem comando de verificacao, embora o AST dessas linguagens ja
existisse desde o ADR-033.

**Decisao.** Duas pecas, ambas deterministicas e sem rede:

1. **`rex_service::doctor`** (`diagnose(&cfg)`, `diagnose_service(&svc)`, `diagnose_with(&cfg,
   loader)` para teste com ambiente injetado). Devolve `Doctor { checks, healthy, fails,
   warns }`; cada `Check` tem `group`, `name`, `value`, `level` (`ok`/`info`/`aviso`/`falha`) e
   `hint` opcional, mais `render()` para a CLI e `problems()` para filtrar. Grupos:
   - `ambiente`: versao (`rex <versao> (<os> <arch>)`) e workspace (existe? -> `falha` se nao);
   - `modelo`: `api_key` **mascarada** (`sk-o…6789 (25 chars)` + a variavel de origem) ou
     `falha` com a dica de definir `REX_API_KEY`/`OPENROUTER_API_KEY` no ambiente ou `.env`;
     `modelo` resolvido;
   - `indice`: arquivos/fontes/simbolos/referencias, delta da varredura (`relidos`/`reaproveitados`/
     `removidos`), caminho e bytes do cache `.rex/index.json`, e **uma linha `ast.<linguagem>`
     por linguagem-fonte** (`1/1` = `ok`, `0/1` = `aviso` com a dica de sintaxe invalida);
   - `chassi`: shell (persistente/por comando), aprovacao (`off`/`destructive`/`always`),
     historico, web (ligado/desligado + hosts privados), contexto (chars antecipados, por
     resultado, gatilho de compactacao, guarda);
   - `sessoes`: quantas `.jsonl` e o diretorio.
   **`doctor` nunca falha por ambiente incompleto**: nao chama o modelo, nao abre rede e nao
   executa shell — so relata. `healthy` e `fails == 0`; aviso nao e falha.
   A CLI (`rex doctor [--root DIR] [--json]`) imprime `[ok   ] grupo.nome: valor` com a dica
   embaixo (`        -> ...`), o cabecalho com `fails/warns` e sai sempre **0** — o relatorio e
   o produto, quem decide e quem le. `--json` serve `jq`/dashboard.
2. **`actionplan::test_command`** cresceu pelos marcadores de build das mesmas linguagens do
   AST: `go.mod` -> `go test ./...`, `pom.xml` -> `mvn -q test`, `build.gradle`/
   `build.gradle.kts` -> `gradle test` (depois de `Cargo.toml`, `package.json` e antes de
   Python, mantendo a ordem de deteccao que ja existia).

**Consequencia.** Um comando responde "por que nao funciona aqui" sem gastar token de modelo e
sem vazar segredo (a chave sai mascarada; `mask("") == "(vazia)"`, chave curta vira `***…3 chars`).
O plano de acao deixa de ter ponto cego em Go e Java. Testes: 8 unit em `rex_service::doctor`
(mascara nao vaza, sem chave e falha com dica, com chave fica saudavel e mascarada, workspace
inexistente e falha, relata AST por linguagem, sintaxe quebrada avisa sem falhar, render alinha
dica, `problems` so traz aviso/falha) + 4 e2e em `doctor_e2e` (relatorio pelo servico, workspace
real do projeto com AST em Rust/Python/JS, `--json` serializavel, indice reusa cache entre duas
chamadas) + 2 unit em `rex_agent::actionplan` (marcadores `go.mod`/`pom.xml`/`build.gradle.kts`
viravam comando de teste; pedido de escrita em projeto Go/Java deixa de ficar sem verificacao).
**351 testes no workspace, 0 falhas** (era 338).

---

## ADR-035 — o diagnóstico na janela (`rex doctor` sem terminal)

**Contexto.** O `rex doctor` (ADR-034) vive só na CLI. Quem usa a janela — o público do
produto — teria de abrir um terminal para saber que falta chave de API. E o `doctor` é
exatamente a pergunta que a janela deveria responder sozinha ao abrir.

**Decisão.**

1. **Comando Tauri `doctor`** devolvendo `Doctor` (o mesmo `diagnose_service` da CLI, mesmo
   caminho de código — não há um segundo diagnóstico "de UI"). Síncrono: não chama o modelo,
   não abre rede, não executa shell.
2. **Chip de saúde no cabeçalho** (`#health`, `hidden` até a primeira resposta): `saudável`,
   `N aviso(s)` ou `N falha(s)`, com classe `.ok`/`.warn`. Custa um refresh do índice, então
   só é atualizado no boot — o diálogo é que se pede sob demanda (botão **Doctor**).
3. **Diálogo `<dialog>`** agrupado por `group`, linha a linha com `level` (`ok`/`info`/
   `warn`/`fail` como o serde serializa, não os rótulos pt-BR do `render()` da CLI) e o
   `hint` embaixo quando existe. O texto do relatório de texto continua sendo o da CLI: a
   janela desenha, não reformata.
4. **Contrato ampliado, não contornado.** `contract_ui.rs` ganhou o teste do diálogo: lê
   `doc.*` e `chk.*` do `main.js` real e exige que existam no `Doctor`/`Check` serializados;
   e afirma a lista fechada de `level` (`ok`/`info`/`warn`/`fail`) — o CSS pinta `.lv.ok`,
   `.lv.fail`; renomear um nível quebraria o diálogo em silêncio.

**Consequência.** A janela responde sozinha "por que não funciona aqui" e o relatório da CLI
e o da janela são o mesmo objeto. Nenhum campo novo de Rust foi inventado para a UI: os que
faltavam existiam e passaram a ser cobrados.

Testes: 1 em `contract_ui` (diálogo × `Doctor`, campos do item e os quatro níveis) —
quantidade total inalterada em `rex-service`, **352 no workspace, 0 falhas**.

---

## ADR-036 — Compactação ancorada no índice (âncora estrutural)

**Contexto.** O ADR-021 deixou explícita a limitação: o resumo da compactação é **lexical**.
Depois de estigado um `read_file`, o stub dizia `read_file(limit=30, path="src/f0.rs")` e as
linhas-âncora (erro de compilador, `arquivo:linha`), mas **não** dizia o que havia naquele
trecho. O modelo sabia que tinha lido o arquivo e não sabia *onde* estava o que ele viu —
então a releitura pós-compactação reabria o arquivo inteiro (`path` sem `offset`), pagando de
novo o texto que a compactação acabou de liberar.

O índice já sabia a resposta desde o ADR-018/ADR-020: `IndexedFile.symbols` tem nome, tipo,
linha e fim de cada símbolo. Faltava ligar as duas pontas.

**Decisão.**

1. **Tipos no `rex-core`** (`structure.rs`): `QueryKey { path, from, to }`,
   `StructSym { name, kind, line, end_line }`, `QueryAnswer { symbols, total_lines, lang }` e
   `keys_of(name, args)` — a tradução "chamada de leitura → faixa de linhas". `read_file` gera
   uma chave (`offset` default 1, `to = from + limit - 1`, ausente = até o fim);
   `read_files` gera uma por caminho com o mesmo `limit`/`offset`. Qualquer outra ferramenta
   devolve vazio: não existe faixa de linhas em shell ou busca. Caminho normalizado (`\` → `/`,
   sem `./`) para casar com a chave do índice.
2. **Consulta no `rex-index`** (`structure.rs`): `answer(idx, key)` devolve os símbolos **que
   caem na faixa** (interseção com `line..end_line`) e o `total_lines`. Arquivo desconhecido
   devolve `total_lines == 0` — e aí **não há** linha estrutural: melhor nada que linha errada.
3. **Texto no `rex-budget`** (`summary.rs::structural_line`):
   `estrutura: src/x.rs linhas 10-40/120 · function retry_after (12-30), struct Caixa (32-40)`,
   com teto de 4 símbolos (`+N outro(s)`) e 240 chars. Entra **antes** das âncoras lexicais no
   stub; o prefixo `[resultado compactado` e a frase final continuam os mesmos (o contrato
   observável do ADR-021 não mudou).
4. **Injeção por trait** (`compaction.rs::Structure`) — `compact_history_with(messages, keep,
   slack, &structure)` consulta o índice; `compact_history(...)` (assinatura antiga) usa
   `NoStructure` e continua existindo. `rex-budget` **não** depende de `rex-index`: quem
   implementa o trait é o `rex-agent` (`SupportedStructure(handle)`), que já tinha o índice.
   O `Agent` lê o índice **em memória** (sem `refresh()`), o que significa: arquivo indexado
   antes do turno ganha âncora; arquivo criado pelo próprio turno pode ficar sem ela — mesma
   política do cache do turno, que é limpo a cada ação (ADR-016).
5. **Observável**: `Compaction.structural_lines`, `BudgetMeter.compacted_structural`,
   `Metrics.compacted_structural`, `TurnEvent::Compacted { dropped, anchors, structural }`,
   painel (`+ N estrutura(s)`) e a linha do evento no stream.

**Consequência.** O stub de uma leitura compactada passa a dizer **o que havia lá**, com
linha de início e fim: a releitura vira `read_file(path, offset=12, limit=19)` em vez de
reabrir o arquivo. A compactação continua lexical no que não é leitura de arquivo (shell,
busca, web) — não há estrutura indexada para esses resultados, e o ADR-021 segue valendo.

Testes: 15 novos (5 em `rex_core::structure`, 2 em `rex_index::structure`, 5 unit de
`structural_line` + stub no `rex_budget::summary`, 3 e2e em `structural_stub_e2e`) —
**367 no workspace, 0 falhas, 0 warnings** (era 352).

---

## ADR-037 — Releitura pós-compactação ampliada até o símbolo inteiro

**Contexto.** O ADR-036 deu ao stub a linha estrutural: o modelo passa a saber que na faixa
que ele leu havia `function retry_after (12-30)`. Mas estigar um resultado **devolve o grant**
daquela faixa (ADR-005: a cobertura é função dos resultados vivos). Então a releitura da mesma
faixa não é bloqueada — ela é **atendida de novo, inteira**. É o ping-pong que o ADR-021 tinha
anotado como custo honesto: compacta, o modelo relê, estoura a janela, compacta de novo.

E havia um segundo caso, pior: a faixa pedida cortava um símbolo ao meio (`offset=12, limit=8`
numa função de 19 linhas). O modelo recebia meia função, descobria pela linha estrutural que o
resto existia e pedia outra leitura — duas voltas para o que caberia numa.

**Decisão.**

1. **`StructSym.clipped`** (`rex-core::structure`): a consulta ao índice (`rex_index::structure::answer`)
   marca `clipped = s.line < key.from || s.end_line > to` — o símbolo **não cabe** na faixa
   entregue. É o sinal de "aqui há mais coisa do que o modelo recebeu".
2. **`expand_range(key, ans) -> Option<(u32, u32)>`** (`rex-core::structure`): devolve a faixa
   estendida até `line..=end_line` de **todos** os símbolos cortados. `None` = nada a ampliar
   (a faixa já é a certa) — o caminho antigo continua valendo, sem caso especial.
3. **Reconhecimento por argumento, não por texto** (`rex-agent::reread`):
   - `index_calls(messages)` (em `rex-budget::compaction`) reconstrói `tool_call_id → (nome, args)`
     das chamadas já estigadas;
   - `resolve_range(prev, prev_args, name, args)` (em `rex-budget::summary`) compara a **chave
     canônica** de argumentos (`Value` sem `preserve_order` → ordem de chaves não conta) e devolve
     `Some([from, to])` só para `read_file`; `read_files` (várias faixas), `search_text`,
     `run_command` e `web_fetch` devolvem `None`: nesses não existe "faixa de linhas".
   - `reread::matched(messages, call)` casa as duas coisas e exige que o resultado anterior esteja
     **estigado** (`msg.compacted == true`). Se o resultado está vivo, quem decide é o gate de
     cobertura — esta função não interfere.
4. **A ampliação acontece no `run_loop`, antes do despacho** (`Agent::widen_reread`): com a
   chamada reconhecida, o índice em memória responde e `offset`/`limit` são **reescritos** para a
   faixa ampliada. O modelo pede o que pediu; o chassi entrega o símbolo inteiro. Sem índice no
   turno, ou arquivo fora dele, a chamada segue intacta.
5. **Observável**: `Metrics.reread_resolved` (quantas releituras foram ampliadas) e
   `Metrics.reread_extra_lines` (linhas a mais entregues; só conta quando a faixa pedida tinha
   `limit` explícito — sem `limit` ela já ia até o fim do arquivo). Painel: linha `releitura`
   (`#m-reread`).

**Consequência.** Depois de compactar, reler a mesma faixa passa a trazer o símbolo **completo**
numa volta só: o caso "meia função" deixa de existir e a repetição deixa de ser idêntica à
anterior (a janela recebe algo novo, então a estagnação do orçamento não é zerada por engano).
O cache do turno continua limpo a cada ação (ADR-016): a ampliação é recalculada, não memorizada.

**Não feito de propósito.** Não há ampliação para `search_text`/`web_fetch`/`run_command`: esses
resultados não têm faixa de linhas indexada. E a ampliação não vale para resultado **vivo** — aí
a leitura repetida é bloqueada pelo gate, que é o comportamento correto (ADR-005).

Testes: 11 novos — 4 unit em `rex_agent::reread` (`matched`/`widen`), 3 unit de
`clipped`/`expand_range`/`resolve_range` (`rex-core::structure`, `rex-index::structure`,
`rex-budget::summary`) e 4 e2e em `reread_e2e` — **378 no workspace, 43 suítes, 0 falhas,
0 warnings** (era 367 em 42).

---

## ADR-038 — Releitura ampliada também dentro do `batch` (F7.21)

**Contexto.** O ADR-037 amplia a releitura de faixa já compactada, mas só olhava chamadas de
**topo**: `Agent::widen_reread` recebia o `ToolCall` do modelo e reescrevia `offset`/`limit`
antes do despacho. O `batch` (ADR-015) despacha por dentro (`rex-tools::batch::run`), então um
`read_file` **dentro** de `calls` chegava ao disco com a faixa crua — o modelo pedia "a função
inteira" e recebia meia função de novo, gastando uma volta.

**Decisão.**

1. A ampliação passou a **acompanhar o despacho**: o `batch` recebe um hook opcional
   (`BatchHook`) com `expand(&self, tool, args) -> Option<(args, extra_lines)>`, chamado item a
   item **antes** de `dispatch`. `rex-tools` não sabe o que é índice nem compactação — só pergunta.
2. O chassi (`rex-agent::reread::BatchWiden`) é quem responde: usa o mesmo `matched`/`widen` do
   ADR-037, mas agora resolvendo por **argumentos** (`resolve_range`) em vez de `ToolCall` — a
   chamada do `batch` não é `ToolCall`, só `(tool, args)`.
3. **Item com dependência não é reescrito.** Um `read_file` que `depends_on` outra chamada
   pode ser lido depois de uma **escrita** da mesma volta: a faixa do índice seria a de antes da
   escrita, e o modelo receberia uma faixa errada com cara de certa. Anular é mais honesto — a
   chamada segue com os argumentos do modelo.
4. **Contabilidade**: a ampliação feita dentro do `batch` soma nas **mesmas** métricas
   (`reread_resolved`, `reread_extra_lines`) que a de topo, para o painel não ter dois números
   para a mesma coisa. O hook precisa devolver quantas linhas a mais entregou, porque depois de
   entrar no `batch` ninguém mais vê o "antes".
5. **Observável**: a métrica nova **nenhuma**. O que mudou é que o número que já existia passa a
   contar as ampliações dentro do `batch` também.

**Não feito (de propósito).** Não amplia item de `batch` com `depends_on` (item 3). Não amplia
`read_files` dentro do `batch` (o hook devolve `None`: um `offset`/`limit` único para vários
arquivos ampliaria cada um por uma faixa diferente e não há como escrever isso em um argumento).

**Testes: 8 novos** — 5 unit em `rex_agent::reread` (batch reconhecido por argumentos; item com
dependência não é reescrito; faixa que já cabe volta intacta; batch sem releitura estigada volta
intacto; releitura de topo continua funcionando) e 3 e2e em `reread_batch_e2e` (o `read_file`
dentro do `batch` chega ampliado e traz a linha 11; item com `depends_on` não é ampliado; faixa
que já cobre o símbolo não é reescrita) — **386 no workspace, 44 binários de teste, 0 falhas, 0
warnings** (era 378).

## ADR-039 — Compactação ancorada no `RefGraph`: o papel do símbolo no stub (F7.22)

**Contexto.** A âncora estrutural do ADR-036 diz *o que* estava na faixa lida:
`function retry_after (12-30)`. Isso já é muito melhor que nada, mas responde só
"o quê" e "onde". Quem lê o stub não sabe **quanto aquilo importa**: uma função
folha que ninguém chama e uma função-hub usada por vinte arquivos aparecem com a
mesma cara — e a decisão de reler (ou de mexer) é justamente sobre isso. O
`RefGraph` do ADR-020 já responde `callees` e `referencers` em memória; a
informação existia e o resumo a jogava fora.

**Decisão.** O stub passa a carregar o **papel** de cada símbolo, vindo do grafo:

```
estrutura: src/x.rs linhas 1-40/120 · function retry_after (12-30) chama 3, usado por 7
```

1. **De onde sai.** `rex_index::structure::answer_with(index, graph, key)` preenche
   `StructSym::calls_out` (quantos símbolos distintos do projeto o corpo dele chama
   — `RefGraph::callees`) e `StructSym::called_by` (quantos sites o referenciam —
   `RefGraph::referencers`). `answer(index, key)` continua existindo e devolve os
   dois em zero (equivalente a `RefGraph::default()`): quem não tem o grafo não
   ganha papel, em vez de ganhar papel errado.
2. **Texto é do `rex-budget`.** `summary::role_of` formata: primeiro quem ele chama,
   depois quem o usa; **zero em ambos → string vazia** (nada é impresso). O
   símbolo isolado continua saindo exatamente como antes — sem parêntese, sem
   "0 chamada", sem ruído. É a regra do ADR-021: o stub não inventa.
3. **O grafo não é reconstruído a cada compactação.** `IndexHandle::read_graph`
   constrói o `RefGraph` sob demanda e o reaproveita enquanto a **geração** do
   índice não muda (`graph_for: Option<u64>`). Um turno compacta dezenas de vezes
   contra o mesmo índice; antes cada consulta pagaria um `RefGraph::build` linear
   sobre todas as referências guardadas.
4. **O lado do agente** é `SupportedStructure`, que já existia: passou a usar
   `read_graph` em vez de `read`, então o mesmo handle serve índice e grafo sob o
   mesmo lock, e o `Agent` continua sem saber que existe grafo (a trait
   `CompactStructure` não mudou).
5. **Nada de nova travessia de disco.** O papel vem do índice em memória: arquivo
   indexado antes do turno ganha papel; arquivo criado *no* turno pode sair sem —
   mesma política registrada no ADR-036.

**Consequência.** `StructSym` ganhou `calls_out`/`called_by` (campos públicos,
preenchidos só pelo índice — o resto do código os lê); `RefGraph::role(&self, name) -> (u32, u32)` expõe o
par de uma vez; `IndexHandle::read_graph` é a leitura recomendada para quem precisa
de índice + grafo; `rex-budget` **não** passou a depender de `rex-index` (recebe
números, formata). O `MAX_STRUCT_CHARS` (240) e o teto de 4 símbolos do stub
continuam valendo: o papel entra no mesmo orçamento da linha estrutural e o corte
é o mesmo `clip`.

**Não feito (de propósito).** Não se imprime *quem* chama (nomes): em hub com 20
referências a linha estouraria o teto por causa de um símbolo e os outros três
sairiam do resumo. Número + o `IMPACTO` que já vai em `messages[0]` (ADR-020)
cobrem o caso.

**Testes: 5 unit + 3 e2e (`role_stub_e2e`). Total no workspace: 394 passed, 0 failed.**

---

## ADR-040 — Faixa por arquivo em `read_files` e papel no `--outline` (F7.23)

**Problema.** `read_files` recebia `paths: ["a.rs", "b.rs"]` e um `limit` só, comum a
todos. Quem precisava da linha 300 de um arquivo e da linha 10 de outro pagava duas
chamadas `read_file`. A F7.21 (ADR-038) deixou `read_files` de fora da ampliação
justamente por isso: com uma faixa só para vários arquivos, ampliar significaria
inventar uma faixa que o argumento não consegue expressar.

**Decisão.** `paths` aceita **duas formas na mesma chamada**:

```json
{"paths": [{"path": "a.rs", "offset": 300, "limit": 20}, "b.rs"], "limit": 40}
```

item objeto = faixa própria daquele arquivo; item string = herda a faixa do topo. A
entrada herda **o que não declarou** (só `offset` na entrada + `limit` no topo dá
`from = offset` com o limite comum) e o que declarou vence o topo — não soma nem
mistura. Entrada sem `path`, com caminho vazio ou de tipo errado é ignorada, como já
era com a string vazia.

**Uma tradução só.** `rex_core::structure::read_keys(args)` é a única fonte: a
ferramenta (`rex-tools::tools::read_files`) e a âncora estrutural do stub
(`rex-budget::summary`) chamam a mesma função. Se cada lado interpretasse o
`paths` do seu jeito, o stub diria "linhas 10-40" e a leitura entregaria o arquivo
inteiro — o pior defeito possível num resumo, que é mentir com cara de dado.

**`limit` padrão virou explícito.** Sem nenhum `limit`, a chave ia aberta (`to = None`,
"até o fim") enquanto a ferramenta lia 120 linhas de fato. `READ_FILES_DEFAULT_LIMIT =
120` mora em `rex-core` e fecha o `to` dos dois lados. Era um stub errado de antes que
só aparecia em arquivo com mais de 120 linhas.

**`rex index --outline` mostra o papel.** `chama N, usado por M` ao lado de cada
símbolo, o mesmo número que a linha estrutural do stub já escrevia (ADR-039), agora
para todos os símbolos do arquivo de uma vez. Sai do mesmo `RefGraph::role`.

**Não feito (de propósito).** A ampliação pós-compactação (ADR-037/ADR-038) continua
não valendo para `read_files`: a chamada agrupada pode ter uma faixa por arquivo, e a
ampliação é um par `(offset, limit)` só — ampliar um item exigiria reescrever o objeto
daquele item dentro de `paths`, o que é a chamada seguinte (F7.24 candidata), não uma
reescrita silenciosa de argumento.

> **Superado pelo ADR-041 (F7.24).** Agora que `paths` expressa faixa por arquivo, a
> ampliação pós-compactação passou a valer também para `read_files`, entrada por entrada.
> O texto acima fica como registro do motivo pelo qual ela esperou uma fase.

**Testes: 6 unit (4 em `rex_core::structure`, 2 de spec) + 2 e2e
(`read_files_range_e2e`). Total no workspace: 399 passed, 0 failed.**

## ADR-041 — Ampliação pós-compactação para `read_files` (F7.24)

**Problema.** A F7.20/ADR-037 e a F7.21/ADR-038 ampliam a releitura de um resultado
estigado até o símbolo inteiro, mas só para `read_file`. `read_files` ficou de fora com
uma razão explícita (registrada no ADR-040): a chamada agrupada recebia um `(offset,
limit)` só, e não havia como expressar "a faixa deste arquivo é outra". Sem isso, quem
lia dois arquivos numa chamada e tinha o resultado compactado relia **meia função** dos
dois.

**Decisão.** A objeção caiu com o ADR-040: `paths` já sabe expressar faixa por arquivo
(item objeto). Então a ampliação passou a valer também para `read_files`, **entrada por
entrada** — e a reescrita acontece na própria entrada:

- entrada **string** vira objeto `{"path", "offset", "limit"}` (é a única forma de dizer
  a faixa daquele arquivo; o `path` é preservado como veio);
- entrada que **já era objeto** ganha `offset`/`limit` próprios, mantendo os campos que
  já tinha;
- entrada que não precisa de ampliação, e qualquer outro campo dos argumentos (o `limit`
  do topo, por exemplo), ficam **exatamente como vieram**;
- a chamada só é reconhecida como releitura se `(ferramenta, argumentos canônicos)`
  bater com uma chamada estigada — a comparação é a mesma do ADR-037, agora contra o
  objeto de argumentos inteiro (a ferramenta agrupada não é `ToolCall`, então
  `resolve_range`, que só conhece `read_file`, não servia: `reread::repetida` compara
  nome + `serde_json::Value`, com ordem de chaves irrelevante por `BTreeMap`);
- item de `batch` com `read_files` também é ampliado (a regra do `depends_on` continua:
  quem declara dependência não é reescrito).

**Uma tradução só, de novo.** `rex_core::structure::read_keys_indexed(args)` devolve
`(posição_no_array, QueryKey)` — a posição é o que permite reescrever **aquela** entrada
— e `with_entry_range(args, pos, from, to)` faz a reescrita. As duas moram em `rex-core`
porque são a mesma gramática que `read_keys` já usava: se a ampliação interpretasse
`paths` de um jeito e a leitura de outro, o stub diria uma faixa e a leitura entregaria
outra.

**Contabilidade.** `Widen::extra_lines` continua sendo o que era para `read_file`;
`read_files` sempre fecha a faixa (ADR-040), então "linhas a mais" é a diferença entre a
faixa pedida pela entrada e a faixa que ela passa a pedir — somada por entrada. As
métricas são as mesmas de antes (`reread_resolved`, `reread_extra_lines`), sem campo novo
e sem tocar no painel.

**Não feito (de propósito).** `read_files` dentro de `batch` com `depends_on` continua
fora, pela mesma razão do ADR-038 (o arquivo pode ter sido escrito na mesma leva). E a
ampliação não mexe no `limit` do topo: a faixa ampliada mora na entrada, e o topo volta
intacto — reescrever os dois daria uma faixa que nenhum dos dois lados combinou.

**Testes: 5 unit (3 em `rex_core::structure`, 2 em `rex_agent::reread`) + 3 e2e
(`reread_read_files_e2e`). Total no workspace: 408 passed, 47 suítes, 0 failed.**

## ADR-042 — `depends_on` seletivo na ampliação + grafo visível (F7.25)

**Problema (dois pontos, mesma família: o chassi sabia algo e não contava).**

1. A ampliação pós-compactação dentro de `batch` (ADR-038) barrava o item por **qualquer**
   `depends_on`: `{"id":"a", "tool":"read_file", ..., "depends_on":["b"]}` onde `b` era um
   `list_files` continuava com a faixa curta, embora `list_files` não mude o disco. O
   modelo pedia a função inteira e recebia meia — sem motivo.
2. O índice sabia quantas referências extraiu (`stats.refs`, ADR-020) e o `doctor` sabia
   quantos símbolos são usados por outro (F7.17), mas o **painel** só mostrava símbolos e
   AST: quem olhava a janela não distinguia "índice que catalogou nomes" de "índice que
   sabe quem usa quem".

**Decisão 1 — allowlist de leitura (`rex_agent::reread::NAO_ESCREVE`).** A pergunta deixou
de ser "tem `depends_on`?" e passou a ser "a dependência pode ter mudado o disco?":

- `write_file`, `edit_file`, `run_command` e **ferramenta desconhecida** são tratadas como
  escritoras (o conservadorismo fica do lado de não ampliar: faixa velha com cara de nova
  é pior que faixa curta);
- `list_files`, `read_file`, `read_files`, `search_text`, `send_message`, `read_messages`
  e `web_fetch` não escrevem nada;
- `ids_sujos(calls)` devolve os ids sujos e é **fechado por transitividade**: item que
  espera por outro que espera por uma escrita roda depois dela e também lê disco novo;
- `id_de` espelha a regra de id do `batch` (sem `id`, o próprio índice vira id).

**Decisão 2 — o grafo ao alcance de quem olha.** `IndexStatus` ganhou `refs` (arestas
extraídas) ao lado de `symbols`, o painel ganhou a linha `referências` (`#st-refs`) e o
`doctor` ganhou o item `indice.grafo` (`N/M simbolo(s) usados por outro`). O nível desse
item é `Ok` quando há símbolo usado e `Info` quando não há: workspace de arquivo único
tem símbolos que ninguém chama, e isso é informação, não defeito — **corrigido no caminho**,
porque a primeira versão emitia `Warn` e sujava o diagnóstico de um projeto de exemplo
saudável.

**Contrato.** `st.refs` é cobrado pelo `contract_ui` (o teste que lê o `main.js` de verdade
e exige cada `st.*` no `IndexStatus` serializado) — campo renomeado sem trocar o JS quebra
ali, não em produção.

**Testes.** 2 unit em `rex_agent::reread` (`item_que_depende_de_leitura_e_ampliado`,
`dependencia_transitiva_de_escrita_barra_a_ampliacao`), 2 e2e em `reread_batch_e2e`
(`item_que_espera_leitura_ainda_e_ampliado`,
`dependencia_transitiva_de_escrita_continua_barrando`) e 2 unit em
`rex_service::doctor` (`grafo_relata_simbolos_usados`,
`grafo_zerado_e_informacao_e_nao_aviso`). Total no workspace: 414 passed, 0 failed.

## ADR-043 — Nomes no papel do símbolo + `rex team --roles` (F7.26)

O stub já dizia o **tamanho** do papel (`chama 3, usado por 7`, ADR-039) e o ADR-039
registrou explicitamente que os nomes ficaram de fora: num hub com 20 referências a
lista estouraria o teto de 240 chars por um símbolo só e os outros três sairiam do
resumo. O caso comum, porém — símbolo com um ou dois chamadores — pagava caro demais
por essa proteção: `chamado por 1` não diz *quem*, e é justamente o nome que responde
"posso mexer aqui?".

**Decisão 1 — lista completa ou nada.** `StructSym` ganhou `callees: Vec<String>` e
`callers: Vec<String>` (`rex-core::structure`). `RefGraph::role_names(name)` devolve as
duas listas **somente** quando completas e curtas: acima de `MAX_NAMED_ROLE = 4` nomes,
ou quando algum site de uso cai fora de qualquer símbolo (código de topo, `use`), o lado
volta vazio. Meia lista é pior pista que o número — quem lê acharia que viu todos.
`role_of` (`rex-budget::summary`) então escolhe por lado: `chama folha` quando há nomes
verdadeiros (`nomes.len() == n`), `chama 9` quando não há. O teto de chars não mudou.

**Decisão 2 — quem usa é o símbolo que contém a linha.** `caller_owner(path, line)`
acha o símbolo do próprio arquivo que cobre a linha do uso; em aninhamento vence o de
menor faixa (o mais interno, que é quem de fato executa a chamada). Uso fora de símbolo
derruba a lista daquele lado, como acima.

**Decisão 3 — `rex team --roles`.** A CLI usava sempre `default_team()`; passou a usar
`TurnService::roster_specs(roles)`, a **mesma** validação que a janela usa (ADR-030).
Nome desconhecido é recusa com saída 2 (não cai calado na equipe padrão), a ordem do
pedido é preservada (é ela que decide quem fala primeiro) e `--roles` ausente mantém a
equipe padrão. `roles_of` (parser do `--roles a,b`) é testável à parte.

**Não feito de propósito.** Não há corte por "primeiros dois nomes": a lista é tudo ou
nada. Cortar exigiria um formato novo (`+12 outros`), que o teto de 240 chars não
garante caber junto com os outros três símbolos da faixa.

**Testes.** 2 unit em `rex_index::refs` (lista completa quando poucos; lista vazia acima
do teto e quando o uso cai fora de símbolo) + 3 unit em `rex_budget::summary` (`chama
folha, usado por usa/usa2`; volta para contagem quando a lista vem vazia; `papel_so_com_
um_lado_aparece` atualizado) + 1 unit em `rex-cli` (`roles_of`: `--roles=a,b`, com
espaços, e flag ausente). Os 2 e2e de papel em `role_stub_e2e` foram atualizados para a
forma nova. Total no workspace: **421 passed, 0 failed**, 47 suítes.

## ADR-044 — Métrica de cache de prompt do provedor (F8.1)

**Problema.** O REX reportava `prompt_tokens` e `completion_tokens`, e só. Quem usa
cache de prompt do provedor (OpenRouter/OpenAI `cached_tokens`, DeepSeek
`prompt_cache_hit_tokens`) não tinha como saber se o prefixo estava de fato batendo:
sem métrica não há como provar que a compactação/ordem estável do prompt (F8.9) está
funcionando, e "cache hit" ficava no chute.

**Decisão 1 — `cached_tokens` é campo de primeira classe em `Usage`.**
`rex_core::Usage` ganhou `cached_tokens: u64` (default 0). Zero significa "o provedor
não reportou ou o prefixo não bateu" — os dois casos são indistinguíveis por contrato,
e é assim de propósito: nenhum dos dois permite ação diferente nesta camada.

**Decisão 2 — o parse entende os três dialetos.** `cached_tokens_of(usage)` em
`rex-llm::openrouter` lê, nesta ordem: `prompt_tokens_details.cached_tokens` (OpenAI /
OpenRouter), `prompt_cache_hit_tokens` (DeepSeek e compatíveis) e `cached_tokens` no
topo. O valor é **limitado a `prompt_tokens`**: provedor que reporta cache maior que o
prompt (acontece com contagem assíncrona) não infla a métrica do turno.

**Decisão 3 — o medidor agrega e clampa.** `BudgetMeter::cached_tokens` soma por turno
em `count_model_call(prompt, completion, cached)`; `Metrics.prompt_cache_hits` expõe o
total. O `finish()` copia do medidor, como os demais campos — nada de contar chamada
em dois lugares.

**Decisão 4 — a janela mostra.** `contract.ts` declara `prompt_cache_hits: number`
(o teste `contract_ui` cobra a paridade), e a UI mostra "cache do prompt" como
`Stat`/`KV` com `cache / prompt` ao lado de tokens. i18n nos três locales.

**Não feito de propósito.** Não há, nesta fase, envio de `cache_control` nem
reordenação do prompt para maximizar o prefixo (isso é F8.9): primeiro se mede, depois
se otimiza — otimizar sem medir é fé, não engenharia.

**Testes.** 2 unit em `rex-llm` (`cached_tokens_dos_tres_dialetos`, clamp em
`cached_maior_que_o_prompt_e_limitado`) + 1 unit em `rex-budget`
(`count_model_call_soma_cache_e_limita_ao_prompt`) + 3 e2e em
`rex-service/tests/prompt_cache_e2e.rs` (métrica chega no `Metrics`; zero quando o
provedor não reporta; clamp de ponta a ponta).

---

## ADR-045 — Contexto: argumentos volumosos e a volta em curso protegida (F8.3)

**Problema.** Dois vazamentos de janela que o harness Python ja tratava e o REX nao:

1. **Argumento reenviado em toda volta.** Um `write_file` de 30 KB volta para o modelo
   em *todas* as chamadas seguintes do turno, dentro de `tool_calls`. O efeito da
   escrita ja esta no disco e o resultado da ferramenta ja disse o que foi feito: o
   texto e' peso morto. Um turno de 10 voltas pagava 300 KB de prompt por nada.
2. **A volta em curso era elegivel a compactacao.** A compactacao roda antes de chamar
   o modelo. Estigar um resultado que acabou de chegar (ou os argumentos que o modelo
   acabou de emitir) entrega a ele um stub de um texto que ele **nunca viu** — o
   modelo entao relia a faixa ou reescrevia o arquivo, gastando mais turno.

**Decisao.**

- `compaction::Options { proteger_desde, arg_stub_threshold }` e
  `compact_history_opts(...)` fazem dois passos:
  1. resultados de ferramenta antigos viram stub (como antes), **sem tocar** em nada de
     `proteger_desde` para frente;
  2. cada string de argumento maior que `ARG_STUB_THRESHOLD` (2 000 chars) vira
     `<N chars omitidos - ja gravado na execucao da chamada>`, recursivamente
     (objeto/array/string).
- `current_round_start(messages)` = indice da ultima mensagem `assistant` (ou `None`).
  Dali para frente esta' a volta em curso: a propria `assistant` (com os argumentos que
  o modelo acabou de emitir) e os resultados que ainda nao foram lidos.
- **Ferramentas de leitura nunca perdem argumento** (`ARGS_PROTEGIDOS`: `read_file`,
  `read_files`, `find_symbols`, `read_symbol`): a releitura resolvida pelo indice
  (ADR-037) compara `args` da chamada estigada com os da nova chamada; alem disso sao
  curtos por natureza.
- O **gatilho** (`keep_full + slack`) conta todo resultado vivo, inclusive os da volta
  em curso — a janela que o modelo vai receber e' do tamanho de todos eles. A protecao
  decide so **quem** pode virar stub. Quando nao sobra candidato fora da volta em curso,
  o laco termina com `dropped < to_drop` e a janela fica maior por um turno: e' o
  comportamento correto (melhor janela maior que stub para texto nao lido).
- Metrica: `Metrics.compacted_args` (chamadas estigadas) e
  `Metrics.compacted_args_chars` (chars que deixaram de ser reenviados).

**Testes.** `crates/rex-budget/src/compaction.rs`: argumento de 30 KB vira marcador,
ferramenta de leitura nunca e' estigada, a volta em curso fica inteira,
`current_round_start` aponta a ultima `assistant`, e a suite `reread_batch_e2e`
(ADR-037/042) continua verde — a ampliacao da releitura dentro de um `batch` depende
de os argumentos da leitura sobreviverem.

## ADR-046 - Cache de ferramentas com versao e invalidacao fina (F8.2)

**Contexto.** O `ToolCache` (ADR-016) vivia **um turno so** (`let mut cache = ToolCache::new()`
dentro do laco), enchia em 64 entradas e, ao encher, fazia `entries.clear()` — perdia tudo.
Qualquer acao chamava `cache.clear()`, entao ler `a.rs`, escrever `b.rs` e reler `a.rs` era
sempre miss. E `?novelty` nunca entrava no cache: justo o caso em que a chamada repetida
deveria ser servida de memoria.

**Decisao.**
1. **LRU** (`evict_lru`) em vez de `clear()`: sai a entrada menos recentemente usada.
2. **Versao por arquivo** (`Stamp = (mtime_ms, size)`): cada entrada guarda o que leu.
   `get_fresh` confere o `stat` — disco igual e' hit, disco mudado e' miss (a entrada sai
   e conta em `stale_evictions`). Um `stat` por caminho, sem ler conteudo.
3. **Invalidacao fina**: `write_file`/`edit_file` derrubam so o caminho tocado
   (`invalidate_path`); `run_command` derruba tudo que veio do disco e **preserva**
   `web_fetch` (`invalidate_disk`).
4. **O cache vive no `Agent`** (`Agent.cache`) e o `TurnService` o compartilha
   (`Arc<Mutex<ToolCache>>` via `with_cache`/`take_cache`): uma leitura feita no turno 1
   pode ser servida no turno 2 se o disco nao mudou.
5. **Chave canonica inclui `max_chars`** do `web_fetch` (o comentario prometia, a chave nao
   fazia).

**Consequencias.** Menos disco/rede por turno, e o hit nao zera a estagnacao (`novelty=false`).
A medicao `metrics.tool_cache_hits` agora conta hits entre turnos tambem - o teste e2e
`cache_between_turns_e2e` fixa os quatro caminhos (hit, miss por versao, miss apos escrita
do proprio turno, e a preservacao do `web_fetch`).

## ADR-047 - Pin do arquivo em estudo na compactacao (F8.4)

**Problema.** A compactacao cortava por ORDEM: quando a janela enchia, viravam stub os
resultados mais antigos, sem olhar o que o modelo estava estudando. Abrir 3 arquivos
novos derrubava o arquivo em estudo, o modelo pedia de novo, e o ciclo
"compacta -> rele -> compacta" queimava voltas e tokens.

**Decisao.** `Options { pin_files, pin_file_results, pin_file_chars }` e
`pinned_indices` em `rex-budget/src/compaction.rs`:

* o arquivo e' "em estudo" quando tem **2+ leituras vivas** no historico (leitura unica
  nao e' estudo - e e' isso que mantem o caminho do ADR-037 intacto: a releitura
  ampliada precisa que o resultado ANTIGO vire stub);
* arquivos ordenados por **recencia** (indice do resultado mais novo), empate por linhas
  entregues, depois pelo caminho (deterministico);
* no maximo `PIN_FILES = 3` arquivos, `PIN_FILE_RESULTS = 2` resultados cada, e o total
  de chars e' `context_budget / PIN_CHARS_DIVISOR` (8);
* o pin **escolhe quem fica** dentro de `keep_full` - `pin_cap = keep_full` - e nunca
  aumenta a janela. Sem esse teto, `3 x 2 = 6` pins somavam aos `keep_full` e a
  compactacao deixava de compactar (regressao pega por `reread_read_files_e2e`);
* fase 2: se o teto de chars continuar estourado, os pins sao soltos um a um (o
  orcamento manda).

**Metrica.** `Metrics.pinned_results` (contador do turno) e `Compaction.pinned`.

**Testes.** `arquivo_em_estudo_sobrevive_a_compactacao`, `pin_nao_aumenta_a_janela`.

## ADR-048 - `context_budget` como segunda regua de compactacao (F8.5)

**Problema.** `RexConfig.context_budget` existia e **nao era lido em lugar nenhum**. A
unica regua era a QUANTIDADE de resultados vivos (`keep_full + slack`): 8 resultados de
200 KB cada passavam sem ninguem reclamar, e o prompt ia inteiro para o modelo.

**Decisao.** Em `compact_results`:

* `history_chars(&messages)` soma conteudo + argumentos de todas as mensagens;
* `excess = total_chars - context_budget` (0 quando `context_budget == 0` ou cabe);
* o gatilho passa a ser `count_over || excess > 0`;
* fase 1 corta ate `dropped >= to_drop && freed >= excess`; o que foi cortado depois de
  `to_drop` e' contado em `Compaction.budget_freed`;
* invariante preservada: a janela nunca fica sem nenhum resultado de ferramenta
  (`live - dropped <= 1` -> para).

**Metrica.** `Metrics.budget_freed_chars` (via `BudgetMeter.count_pins_and_budget`).

**Testes.** `orcamento_estourado_compacta_antes_do_limite_de_quantidade`,
`orcamento_folgado_nao_compacta`.

---

## ADR-049 - Arquivo em estudo: aquisicao de contexto DURANTE o turno (F8.6)

**Contexto.** O chassi so' adquiria contexto **antes** da primeira volta (a antecipacao,
ADR-002). Se o modelo descobrisse o arquivo no meio do turno e o lesse em subfaixas -
o caso normal, porque `read_file` recebe `offset`/`limit` - pagava uma volta por faixa e
cada compactacao seguinte estigava o que ja' tinha lido. O ciclo "le -> compacta -> le"
queima voltas e tokens, e era o buraco mais caro do chassi.

**Decisao.** `rex-agent/src/study.rs`: o agente observa os **grants** de cada leitura
(`file:<path>`, `from`, `to`, `total` - os mesmos do gate de cobertura, ADR-005) e, quando
o mesmo arquivo passa de `STUDY_READS = 2` leituras **com progresso** e de
`STUDY_PERCENT = 25%` das linhas (medido pela **uniao** das faixas, nao pela soma: subfaixa
sobreposta nao conta duas vezes), le o arquivo uma vez e o materializa inteiro em
`messages[0]` - que e' imune a compactacao.

O bloco sai no mesmo formato da antecipacao (`=== ARQUIVO EM ESTUDO: path (N linhas) ===`),
para o modelo ver uma forma so', venha o texto de antes ou de durante o turno.

**Orcamento.** O total materializado no turno e' limitado a `context_budget / 4`
(`StudyTracker::new`). Nao cabe = nao materializa; o turno segue pelo caminho antigo.

**Progresso e' condicao.** Repetir a MESMA faixa nao e' estudar. Sem essa guarda, uma
releitura barrada por `depends_on` (ADR-038) materializaria o arquivo e furaria aquele
contrato - o teste `item_com_dependencia_no_batch_nao_e_ampliado` quebrava. A regra e':
`covered()` tem de **crescer** na leitura.

**Metrica.** `Metrics.studied_files` e `Metrics.studied_chars` (contrato TS).

## ADR-050 (F8.7) - Aquisicao com rank: a busca deixa de ser grep por ordem de indice

**Contexto.** `ContextPlanner::plan` montava o bloco lexical com `lexical_hits`, que
percorria `index.files` na **ordem do indice**, lia cada arquivo inteiro com
`read_to_string` e parava ao completar 12 linhas. Consequencias: (a) o primeiro arquivo
do indice enchia o bloco mesmo sendo irrelevante; (b) nao havia score, entao termo
generico (`fn`, `self`) trazia lixo; (c) o custo crescia com o numero de arquivos vivos,
sem teto; (d) quando o `context_chars` estourava, o bloco cortado era o **lexical** -
justamente o mais valioso.

**Decisao.** Novo modulo `rex_index::rank` (zero dependencia externa):
- `search_lines` pontua cada linha por **cobertura de termos** (variante de BM25 com
  saturacao `tf/(tf+k)` e `idf` implicito pela raridade do termo no indice), devolve
  top-K ordenado por score e **para de ler quando o teto de arquivos varridos acaba**
  (`cfg.prefetch_lines`, knob que estava morto);
- `rank_symbols` pontua simbolos por nome (match exato > prefixo > contido) + peso de
  grafo (`calls_out`/`called_by`), substituindo o `find_symbols(term, 6)` que casava so
  por nome e enchia o bloco de nomes alfabeticamente proximos;
- `slices` agrupa linhas acertadas em **faixas contiguas** (gap <= 3 linhas): o bloco
  mostra o contexto em volta de cada acerto em vez de linhas soltas.

**Orcamento.** O plano passou a ser montado por **fatias com reserva**: simbolos,
estrutura, lexical e referencias tem reserva minima propria, e o que sobra vai para o
lexical. Antes o corte era "em ordem de bloco" e matava o bloco lexical inteiro.

**Consequencia observavel.** `metrics.anticipated_chars` continua igual, mas o bloco
lexical passa a trazer as linhas mais relevantes (nao as primeiras) e o custo e' limitado
por `prefetch_lines`. `cargo test -p rex-index` = 97 testes verdes.

## ADR-051 (F8.8) - Memoria duravel do projeto: fatos que sobrevivem ao processo

**Problema.** O REX nao guardava nada entre execucoes: `Agent` renasce a cada turno
(`Agent::new` por turno no `TurnService`) e a CLI e' processo novo. A unica memoria era
`resume_text` da sessao — 3 turnos, 1.200 chars, so pedido+resposta. Fatos objetivos do
workspace (linguagem, comandos, pontos de entrada, modulos centrais) eram redescobertos
a cada turno, gastando antecipacao e voltas.

**Decisao.** `.rex/memory.json` com dois campos:
- `facts`: derivados do **indice** por funcao pura (`rex_index::memory::facts`) —
  linguagens, arquivos/comandos de build e teste, pontos de entrada, modulos mais
  referenciados (peso por `RefGraph::referencers`). Recalculado quando o indice muda de
  geracao (`IndexHandle::generation`), nunca a cada volta.
- `notes`: o que o **agente** aprendeu (`memory::remember`) — pares curtos com data,
  cortados em `MAX_NOTES`.

`render(ws, max_chars)` devolve o bloco que entra no **system prompt**, antes da
antecipacao: e' estavel (nao muda com a pergunta) e por isso nao quebra o cache de
prefixo do provedor (ADR-044).

**Por que nao e' vetor/RAG.** O que se perde entre turnos neste chassi e' *fato
declarativo* de projeto, nao semantica de documento. Fatos derivados do indice sao
reconcomputaveis e baratos; um store vetorial traria dependencia, custo e deriva
(embedding velho para codigo novo). Quando o caso virar "busca semantica em docs",
a decisao muda — e sera' um ADR novo.

**Invariantes.**
1. Escrita e otimizacao, como o cache do indice (ADR-018): falha de disco nunca derruba
   o turno.
2. Leitura tolerante: JSON invalido = memoria vazia, nunca panic.
3. Determinismo: `facts` sai do indice ordenado; dois builds iguais dao o mesmo bloco.
4. `memory_chars` (env `REX_MEMORY_CHARS`) limita o bloco; 0 desliga.

**Metrica.** `Metrics.memory_chars` — chars do bloco injetado (observavel na janela).

## ADR-052 (F8.9) — Cache de prompt: prefixo estavel e `cache_control` no bloco de sistema

**Problema.** O REX nao tinha **nenhum** mecanismo de cache de prompt. O `messages[0]`
era remontado a cada pedido com `resume` (muda a cada turno) + antecipacao (muda com a
pergunta) + `extra_prompt`, tudo colado num bloco so'. Isso garante prefixo diferente a
cada volta — o provedor nao tem o que reusar, e pior: como o `system` muda inteiro, o
prefixo cacheado da volta anterior e' **inutilizado** mesmo para as regras fixas. Em
cima disso, `parse_response` ignorava `prompt_tokens_details.cached_tokens`: nem dava
para saber se o cache bateu (resolvido em F8.1, ADR-044).

**Decisao.** Duas mudancas que juntas tornam o cache possivel:

1. **Ordem estavel -> volatil no system prompt** (`turn.rs`). O bloco e' montado nesta
   ordem: regras do chassi (constantes) · memoria do projeto (`ADR-051`, muda so' quando
   o indice muda) · antecipacao (muda com a pergunta) · resumo da sessao (muda a cada
   turno). O que e' estavel fica no **inicio**, entao o provedor consegue casar o
   prefixo mesmo quando o fim muda.
2. **Marcador de cache explicito** (`openrouter.rs`). Quando `LlmRequest.cache_system` e'
   verdadeiro, o `system` deixa de ser string e vira lista de blocos com
   `cache_control: {"type": "ephemeral"}` no ultimo bloco — o dialeto Anthropic, que o
   OpenRouter traduz (`prompt_cache_breakpoint` em modelos OpenAI; desconhecido em outros
   provedores, que ignoram o campo). Sem a flag, o payload sai identico ao de antes
   (string simples): nenhum provedor quebra por causa disto.

**Invariantes.**
1. **Opt-out seguro**: `cache_system: false` (ou `LlmRequest::default()`) produz o payload
   antigo, byte a byte. O cache e' um ganho, nunca um requisito.
2. **O conteudo nao muda**: o marcador e' transporte, nao texto. O modelo le' as mesmas
   palavras — o teste compara `messages[0].content[0].text` com o system original.
3. **Metrica fecha o laco**: `prompt_cache_hits` (F8.1) e' o que diz se o prefixo casou.
   Sem numero, "cache ligado" e' fe'. Com ele, a janela mostra `hits / prompt_tokens`.

**Por que nao cachear cada mensagem.** Marcar todo `tool` como bloco cacheavel inflaria o
payload e quebraria provedores sem suporte. Um unico ponto de corte no system e' o que
tem maior probabilidade de acerto (e' o prefixo mais estavel de todos) e o menor custo
de compatibilidade. Se a medicao mostrar que o ganho esta' no meio do historico, o
proximo passo e' um segundo breakpoint — com numero que justifique.

**Metrica.** `Metrics.prompt_cache_hits` (ADR-044) + o par `hits / prompt_tokens` no
card de metricas da janela.


## ADR-053 (F8.10) — Memoria nivel 2 sai do papel: o turno fecha e deixa nota

**Problema.** O ADR-051 entregou dois niveis de memoria, mas so' o nivel 1 (fatos do
indice) estava ligado em producao. `rex_index::memory::append_note` — o gravador das
notas de sessao — era chamado **exclusivamente por testes**: nenhum turno real escrevia
em `.rex/memory.jsonl`. O bloco `=== NOTAS DE SESSOES ANTERIORES ===` existia no codigo
e nunca tinha conteudo. Ou seja: o turno 2 continuava sem saber o que o turno 1 tentou,
exatamente o buraco que o ADR-051 dizia ter fechado.

**Decisao.** `Agent::run_turn` grava a nota no fechamento de **todo** turno que terminou
com `Ok` (conclusao, teto, erro de modelo, cancelamento — todos viram `TurnOutcome`):

- `Agent.touched` acumula os caminhos de disco que as chamadas do turno tocaram
  (`touched_paths`, o mesmo mapa que o cache usa para a versao `(mtime, size)`), zerado
  no inicio de cada turno;
- a nota leva `at_ms`, `session`, `query` (clip 200), `files` (dedup, max 8) e `stop`;
- falha de disco e' **ignorada**: memoria e' bonus, nunca correcao.

**Invariante de isolamento (ADR-030).** As notas sao **escopadas por sessao**. Sessao
nova le' apenas notas dela; fatos do projeto (nivel 1) continuam valendo para todas,
porque descrevem o workspace, nao uma conversa. Foi a primeira tentativa de implementar
sem o escopo que quebrou `sessao_nova_nao_herda_a_anterior`: o pedido da sessao antiga
vazava para o prompt da nova. `memory::render_scoped(root, max_chars, session)` e' a
porta unica; `render(root, chars)` equivale a `session = None` (todas as notas —
diagnostico, testes, CLI sem sessao).

**Metrica.** Nenhuma nova: o ganho e' `metrics.memory_chars` (ADR-051) crescendo com
conteudo, e o prompt do turno seguinte citando o que o anterior fez.

## ADR-054 (F8.11) — A busca lexical para de ler o disco no meio

**Problema.** `rank::search_lines` (ADR-050) pontuava e limitava o numero de **arquivos**
(`prefetch_lines`), mas nao limitava os **bytes** lidos. Um unico log de 50 MB que
estivesse no indice custava 50 MB de `read_to_string` por pedido — mesmo que as linhas
bem pontuadas ja' estivessem nas primeiras. Latencia e memoria crescendo com o tamanho
do arquivo, nao com a qualidade do resultado.

**Decisao.** `MAX_SCAN_BYTES = 4 MiB`: o laco para de ler arquivos ao cruzar o teto. O
corte e' checado **antes** de cada leitura (nao no meio: ler e truncar continuaria
pagando o custo que se quer evitar), e o ranking do que ja' foi lido continua valendo —
nunca se perde o resultado parcial. `search_lines` chama
`search_lines_capped(.., MAX_SCAN_BYTES)`; a variante com teto explicito existe para o
teste poder cortar com 1 byte.

**Invariante.** Projeto pequeno (todo o codigo somado < 4 MiB) le' exatamente o que lia
antes: o teto so' entra em cena quando ha' arquivo grande o bastante para doer.

## ADR-055 (F8.12) — `context_chars_peak`: medir a janela que foi enviada

**Problema.** Os contadores de compactacao (ADR-021/045/047/048) dizem **quantas coisas
sairam** (`compacted_results`, `compacted_args_chars`, `budget_freed_chars`), nao **quao
grande ficou a janela**. Sem esse numero nao da' para responder a pergunta que importa:
"a compactacao esta funcionando?". Um turno podia reportar 12 resultados estigados e
`context_budget` respeitado, e ainda assim mandar 200 KB para o modelo.

**Decisao.** `BudgetMeter::count_context_chars(chars)` guarda o **maior** valor visto no
turno (`context_chars_peak`), medido em `history_chars(&messages)` imediatamente antes de
cada chamada ao modelo — o prompt que de fato e' enviado, depois da compactacao. O pico
(nao a media nem o ultimo) e' o numero certo porque e' o que estoura a janela do
provedor e o que define o custo de entrada.

**Metrica.** `Metrics.context_chars_peak` no card da janela (3 locales + `contract.ts`),
com paridade garantida pelo `contract_ui`.
