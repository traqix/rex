# **Mini Harness — Arquitetura técnica**

**Objetivo:** construir um agente de programação em Python para Windows que utilize modelos do OpenRouter, mas que não dependa do LLM para fazer todo o trabalho de investigação, leitura, organização e validação do código.

A arquitetura terá 26 funcionalidades, organizadas em módulos independentes, com um banco local de conhecimento do projeto.

Minha decisão principal é separar três responsabilidades:

1. **Code Intelligence:** entender o código e suas relações sem utilizar IA.
2. **Context Intelligence:** decidir o que o modelo precisa receber e em qual quantidade.
3. **Agent Runtime:** conversar com o modelo, executar ferramentas, alterar arquivos e validar resultados.

O modelo será responsável por raciocínio, decisões de implementação e resolução de problemas complexos. O Harness será responsável por coletar, estruturar, filtrar e validar informações.

Isso é fundamental: não queremos criar outro chatbot com acesso a arquivos. Queremos criar um motor de engenharia de software que utiliza LLMs como componente.

## **1. Arquitetura geral**

## **MINI HARNESS**

Terminal UI · Sessões · Comandos · Aprovações

**Agent Runtime**

Conversation Manager

Tool Dispatcher

Model Router

Session Manager

**Code Intelligence**

Project Index, AST, símbolos, dependências, call graph, tipos e referências.

**Context Intelligence**

Context Budget, deduplicação, Project Map, Summary Cache e memória.

**Editing & Validation**

Diff Engine, Impact Analyzer, Test Resolver e Error Context.

**Observability**

Token Tracker, logs, métricas, custos e Tool Output Filter.

**Local Project Store**

SQLite · Índices · Grafos · Hashes · Resumos · Histórico

**OpenRouter**

DeepSeek · GLM · Kimi · Qwen · MiniMax · Outros modelos

Uma observação: o banco local não é apenas um cache de arquivos. É a memória estrutural do projeto, que permite ao Harness responder perguntas sobre o código antes de consultar um modelo.

## **2. Organização dos módulos**

Eu utilizaria uma arquitetura modular, mas manteria tudo em um único processo Python inicialmente. Não há motivo para criar microserviços, filas distribuídas ou servidores locais nesta fase.

A estrutura proposta:

```
MINI-HARNESS/
│
├── mini_code.py
├── pyproject.toml
├── .env
├── .gitignore
│
├── config/
│   ├── settings.py
│   ├── models.py
│   └── policies.py
│
├── app/
│   ├── terminal.py
│   ├── commands.py
│   └── session.py
│
├── agent/
│   ├── runtime.py
│   ├── conversation.py
│   ├── dispatcher.py
│   ├── tool_registry.py
│   ├── model_router.py
│   └── prompts.py
│
├── intelligence/
│   ├── indexer.py
│   ├── project_map.py
│   ├── symbols.py
│   ├── nested.py
│   ├── imports.py
│   ├── dependencies.py
│   ├── call_graph.py
│   ├── references.py
│   ├── types.py
│   ├── semantic_search.py
│   └── analyzers/
│       ├── python_ast.py
│       └── treesitter.py
│
├── context/
│   ├── manager.py
│   ├── builder.py
│   ├── budget.py
│   ├── deduplicator.py
│   ├── summary_cache.py
│   ├── task_memory.py
│   └── compaction.py
│
├── editing/
│   ├── diff_engine.py
│   ├── patcher.py
│   └── impact.py
│
├── testing/
│   ├── resolver.py
│   ├── selector.py
│   └── runner.py
│
├── diagnostics/
│   ├── error_context.py
│   ├── output_filter.py
│   └── token_tracker.py
│
├── providers/
│   ├── openrouter.py
│   └── usage.py
│
├── tools/
│   ├── filesystem.py
│   ├── code_tools.py
│   ├── edit_tools.py
│   ├── test_tools.py
│   └── terminal_tools.py
│
├── storage/
│   ├── database.py
│   ├── schema.sql
│   └── repositories/
│
└── .mini-harness/
    ├── index.sqlite3
    ├── cache/
    ├── sessions/
    └── logs/
```

**Importante:** essa é a estrutura lógica de destino. Não criaria todos esses arquivos vazios logo no início. Implementaria os módulos conforme as fases abaixo, mantendo cada responsabilidade isolada desde a primeira versão.

## **3. Responsabilidade de cada módulo**

Vamos detalhar a arquitetura por domínio. Cada funcionalidade terá uma responsabilidade clara, sem duplicar trabalho entre módulos.

### **A.&#x20;**`intelligence/`**&#x20;— Code Intelligence**

Este é o coração técnico do projeto.

| Módulo               | Funcionalidades                   | Responsabilidade                                                |
| -------------------- | --------------------------------- | --------------------------------------------------------------- |
| `indexer.py`         | Project Index, Change-aware Index | Descobrir arquivos, calcular hashes e indexar alterações.       |
| `symbols.py`         | Symbol Reader, Reference Finder   | Localizar símbolos e recuperar definições e referências.        |
| `nested.py`          | Nested Function Resolver          | Reconhecer funções internas, closures e escopos.                |
| `imports.py`         | Import Resolver                   | Resolver imports locais, aliases e módulos.                     |
| `dependencies.py`    | Dependency Expansion              | Expandir chamadas e dependências até uma profundidade definida. |
| `call_graph.py`      | Call Graph                        | Registrar relações entre funções e métodos.                     |
| `types.py`           | Type Resolver                     | Identificar anotações, classes, interfaces e tipos utilizados.  |
| `project_map.py`     | Project Map                       | Produzir um mapa estrutural do projeto.                         |
| `semantic_search.py` | Semantic Search                   | Encontrar código por intenção e significado.                    |
| `analyzers/`         | Análise de linguagem              | Extrair informações sintáticas e semânticas.                    |

**Decisão técnica: dois níveis de análise.**

Não utilizaria um único parser para tudo.

**Nível 1 — Python AST**

Primeira implementação

# **ast**

É nativo do Python. Permite identificar funções, classes, chamadas, imports, decorators, argumentos, anotações e funções aninhadas.

[Documentação oficial](https://docs.python.org/3/library/ast.html?utm_source=chatgpt.com)

**Nível 2 — Tree-sitter**

Expansão multilíngue

# **Tree-sitter**

Suporta análise incremental e múltiplas linguagens, inclusive quando existem erros sintáticos no código. É adequado para Python, TypeScript, JavaScript, Rust e outros ecossistemas.

[Documentação oficial](https://tree-sitter.github.io/tree-sitter/?utm_source=chatgpt.com) · [Bindings Python](https://tree-sitter.github.io/py-tree-sitter/?utm_source=chatgpt.com)

Minha recomendação é implementar Python AST primeiro e criar uma interface comum para os parsers. Depois, adicionar Tree-sitter sem precisar mudar o restante do Harness.

Exemplo de contrato interno:

```
class LanguageAnalyzer:    def parse(self, source, file_path):        ...    def extract_symbols(self, tree):        ...    def extract_imports(self, tree):        ...    def extract_calls(self, tree):        ...    def extract_types(self, tree):        ...    def find_references(self, tree, symbol):        ...
```

Não é necessário que todas as linguagens implementem análise semântica completa de início. Uma linguagem pode oferecer parsing e símbolos, enquanto outra também resolve referências e tipos.

**Limite importante:** um Call Graph feito por AST não é perfeito. Chamadas dinâmicas, reflexão, monkey patching, dispatch por runtime e determinados métodos de instância podem não ser resolvidos estaticamente. Cada relação terá um grau de confiança:

- `EXACT`: resolução comprovada.
- `LIKELY`: associação estrutural provável.
- `UNRESOLVED`: chamada identificada, destino desconhecido.

Isso impede o Harness de apresentar suposições como fatos.

### **B.&#x20;**`context/`**&#x20;— Context Intelligence**

Este é o módulo responsável por economizar tokens.

| Módulo             | Funcionalidade        | Responsabilidade                             |
| ------------------ | --------------------- | -------------------------------------------- |
| `manager.py`       | Context Manager       | Orquestrar a montagem do contexto.           |
| `builder.py`       | Context Builder       | Reunir os dados necessários para uma tarefa. |
| `budget.py`        | Context Budget        | Controlar limite de tokens.                  |
| `deduplicator.py`  | Context Deduplication | Remover conteúdo repetido.                   |
| `summary_cache.py` | Summary Cache         | Reutilizar resumos de código inalterado.     |
| `task_memory.py`   | Task Memory           | Armazenar decisões, progresso e pendências.  |
| `compaction.py`    | Context Compaction    | Compactar históricos extensos.               |

A arquitetura precisa distinguir três tipos de memória:

| Memória             | Conteúdo                             | Duração                                |
| ------------------- | ------------------------------------ | -------------------------------------- |
| Project Memory      | Estrutura, dependências e convenções | Enquanto o projeto permanecer indexado |
| Task Memory         | Objetivos, decisões e pendências     | Entre sessões e tarefas relacionadas   |
| Conversation Memory | Mensagens e resultados recentes      | Durante a execução da conversa         |

E uma quarta coisa, que não é exatamente memória:

**Summary Cache:** armazenamento de conteúdo derivado de arquivos e funções, identificado pelos hashes das fontes.

Por exemplo:

```
CACHE KEY:
sha256(
    source_hash +
    symbol_id +
    summary_version +
    model_id
)

VALUE:
Resumo da função
Dependências
Assinatura
Comportamento observado
```

Quando o código muda, o resumo antigo é invalidado. Quando não muda, é reutilizado.

#### **Como o Context Builder deve funcionar**

Imagine que o usuário peça:

> Modifique a função create_user para verificar se o e-mail já existe antes de salvar.

O Context Builder não deve entregar o repositório inteiro.

Ele monta um pacote:

```
TASK CONTEXT

PROJECT:
Application API

TARGET:
users.service.create_user()

TARGET SOURCE:
[definição completa da função]

DIRECT DEPENDENCIES:
- validate_user()
- save_user()

REFERENCES:
- users.controller.create()
- auth.register()

RELATED TYPES:
- UserCreate
- User

RELATED TESTS:
- test_create_user
- test_duplicate_user

DATABASE:
- UserRepository.exists_by_email()

BUDGET:
5.500 tokens

OMITTED:
- 12 unrelated functions
- 7 unrelated files
```

A função `read_symbol_context()` pode produzir tudo isso usando as informações do índice local.

O modelo pode trabalhar sem precisar descobrir individualmente onde está cada elemento.

### **C.&#x20;**`editing/`**&#x20;— Edição e impacto**

| Módulo           | Funcionalidade       | Responsabilidade                                 |
| ---------------- | -------------------- | ------------------------------------------------ |
| `diff_engine.py` | Diff Engine          | Calcular diferenças entre original e modificado. |
| `patcher.py`     | Aplicação de patches | Aplicar alterações localizadas de forma segura.  |
| `impact.py`      | Impact Analyzer      | Descobrir dependências afetadas pela mudança.    |

Uma regra importante: o modelo deve sugerir a alteração; o Harness deve validar e aplicá-la.

Fluxo:

```
Código original
      |
      v
Patch proposto pelo modelo
      |
      v
Validação de arquivo e hash
      |
      v
Aplicação em memória
      |
      v
Diff original x modificado
      |
      v
Aprovação conforme política
      |
      v
Gravação atômica
      |
      v
Invalidação do índice
```

Não usaria simplesmente `write_file()` para todas as mudanças.

Para uma função de 30 linhas dentro de um arquivo de 2.000 linhas, o Harness deveria modificar apenas aquele bloco.

O patch deve ter uma pré-condição: o hash do arquivo original precisa corresponder ao arquivo que o modelo analisou. Assim evitamos aplicar alterações sobre conteúdo que foi modificado por outro processo.

### **D.&#x20;**`testing/`**&#x20;e&#x20;**`diagnostics/`

| Módulo             | Funcionalidade     | Responsabilidade                                  |
| ------------------ | ------------------ | ------------------------------------------------- |
| `resolver.py`      | Test Resolver      | Relacionar símbolos e testes.                     |
| `selector.py`      | Targeted Testing   | Selecionar quais testes executar.                 |
| `runner.py`        | Execução de testes | Executar e capturar resultados.                   |
| `error_context.py` | Error Context      | Resolver stack traces e exceções.                 |
| `output_filter.py` | Tool Output Filter | Filtrar respostas grandes antes de enviar ao LLM. |
| `token_tracker.py` | Token Tracker      | Registrar tokens, cache, custos e latência.       |

Para Python, começaria com Pytest. Ele permite executar arquivos, funções e classes específicos por identificadores de coleta, além da seleção por expressão `-k`. Isso dá ao Harness uma forma simples de evitar a execução da suíte completa quando não é necessária.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://pytest.org\&sz=32)

pytest documentation+1



### **E.&#x20;**`agent/`**&#x20;e&#x20;**`providers/`

| Módulo             | Funcionalidade       | Responsabilidade                                    |
| ------------------ | -------------------- | --------------------------------------------------- |
| `runtime.py`       | Agent Runtime        | Controlar o ciclo do agente.                        |
| `conversation.py`  | Conversation Manager | Preservar a sequência correta de mensagens e tools. |
| `dispatcher.py`    | Tool Dispatcher      | Encaminhar chamadas para ferramentas internas.      |
| `tool_registry.py` | Tool Registry        | Registrar schemas estáveis.                         |
| `model_router.py`  | Model Router         | Escolher o modelo adequado à tarefa.                |
| `session.py`       | Session ID           | Gerenciar identificadores e sessões.                |
| `openrouter.py`    | Provider Adapter     | Comunicação com OpenRouter.                         |
| `usage.py`         | Usage Adapter        | Interpretar informações de faturamento.             |

Não misturaria a implementação do OpenRouter com o código principal do agente. Assim podemos adicionar outro provedor futuramente sem modificar o motor.

## **4. Banco de dados local**

Eu utilizaria **SQLite**, sem Redis, Postgres ou qualquer outro serviço externo.

O índice será uma base local persistente.

O SQLite também tem FTS5, mecanismo de pesquisa textual completa, que permite criar uma busca inicial eficiente por nomes, assinaturas, documentação e conteúdo de símbolos.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://www.sqlite.org\&sz=32)

SQLite



### **Estrutura inicial de tabelas**

| Tabela             | Armazena                                         |
| ------------------ | ------------------------------------------------ |
| `projects`         | Projetos cadastrados                             |
| `files`            | Arquivos, hashes e informações de indexação      |
| `symbols`          | Funções, classes, métodos e variáveis relevantes |
| `imports`          | Relações de importação                           |
| `references`       | Ocorrências e referências de símbolos            |
| `call_edges`       | Relações entre funções                           |
| `type_definitions` | Tipos, classes e interfaces                      |
| `tests`            | Casos de teste e seus vínculos                   |
| `summaries`        | Resumos por hash                                 |
| `tasks`            | Tarefas e estado                                 |
| `task_memory`      | Decisões e pendências                            |
| `sessions`         | Sessões do agente                                |
| `model_calls`      | Requisições e consumo                            |
| `tool_runs`        | Execuções de ferramentas                         |

### **Relacionamento principal**

**projects**

**files**

**symbols**

references

call_edges

tests

summaries

A regra é: **não armazenar o mesmo código em vários lugares sem necessidade.**

O arquivo original permanece no projeto. O SQLite armazena sua estrutura, identificadores, relações, hashes e metadados. O código é recuperado do disco quando necessário.

Para conteúdo grande e temporário, podemos criar referências locais chamadas `artifact handles`, para o Harness armazenar o resultado e entregar apenas os trechos necessários em uma chamada posterior.

## **5. Fluxo de execução do Harness**

O fluxo precisa ser previsível. O LLM não deve decidir sozinho quando precisa ler arquivos, procurar dependências, calcular impacto ou executar testes.

Vamos criar um fluxo em que o Harness executa essas etapas internamente e disponibiliza operações de alto nível ao modelo.

### **Fluxo 1 — Inicialização e indexação**

\#chatgpt-mermaid-\_r_24k\_{font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";font-size:16px;fill:rgb(13, 13, 13);}@keyframes edge-animation-frame{from{stroke-dashoffset:0;}}@keyframes dash{to{stroke-dashoffset:0;}}#chatgpt-mermaid-\_r_24k\_ .edge-animation-slow{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 50s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_24k\_ .edge-animation-fast{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 20s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_24k\_ .error-icon{fill:rgb(243, 243, 243);}#chatgpt-mermaid-\_r_24k\_ .error-text{fill:rgb(13, 13, 13);stroke:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24k\_ .edge-thickness-normal{stroke-width:1px;}#chatgpt-mermaid-\_r_24k\_ .edge-thickness-thick{stroke-width:3.5px;}#chatgpt-mermaid-\_r_24k\_ .edge-pattern-solid{stroke-dasharray:0;}#chatgpt-mermaid-\_r_24k\_ .edge-thickness-invisible{stroke-width:0;fill:none;}#chatgpt-mermaid-\_r_24k\_ .edge-pattern-dashed{stroke-dasharray:3;}#chatgpt-mermaid-\_r_24k\_ .edge-pattern-dotted{stroke-dasharray:2;}#chatgpt-mermaid-\_r_24k\_ .marker{fill:rgb(143, 143, 143);stroke:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24k\_ .marker.cross{stroke:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24k\_ svg{font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";font-size:16px;}#chatgpt-mermaid-\_r_24k\_ p{margin:0;}#chatgpt-mermaid-\_r_24k\_ .label{font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";color:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24k\_ .cluster-label text{fill:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24k\_ .cluster-label span{color:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24k\_ .cluster-label span p{background-color:transparent;}#chatgpt-mermaid-\_r_24k\_ .label text,#chatgpt-mermaid-\_r_24k\_ span{fill:rgb(13, 13, 13);color:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24k\_ .node rect,#chatgpt-mermaid-\_r_24k\_ .node circle,#chatgpt-mermaid-\_r_24k\_ .node ellipse,#chatgpt-mermaid-\_r_24k\_ .node polygon,#chatgpt-mermaid-\_r_24k\_ .node path{fill:rgb(222, 234, 251);stroke:rgb(83, 154, 248);stroke-width:1px;}#chatgpt-mermaid-\_r_24k\_ .rough-node .label text,#chatgpt-mermaid-\_r_24k\_ .node .label text,#chatgpt-mermaid-\_r_24k\_ .image-shape .label,#chatgpt-mermaid-\_r_24k\_ .icon-shape .label{text-anchor:middle;}#chatgpt-mermaid-\_r_24k\_ .node .katex path{fill:#000;stroke:#000;stroke-width:1px;}#chatgpt-mermaid-\_r_24k\_ .rough-node .label,#chatgpt-mermaid-\_r_24k\_ .node .label,#chatgpt-mermaid-\_r_24k\_ .image-shape .label,#chatgpt-mermaid-\_r_24k\_ .icon-shape .label{text-align:center;}#chatgpt-mermaid-\_r_24k\_ .node.clickable{cursor:pointer;}#chatgpt-mermaid-\_r_24k\_ .root .anchor path{fill:rgb(143, 143, 143)!important;stroke-width:0;stroke:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24k\_ .arrowheadPath{fill:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24k\_ .edgePath .path{stroke:rgb(143, 143, 143);stroke-width:1px;}#chatgpt-mermaid-\_r_24k\_ .flowchart-link{stroke:rgb(143, 143, 143);fill:none;}#chatgpt-mermaid-\_r_24k\_ .edgeLabel{background-color:rgb(252, 252, 252);text-align:center;}#chatgpt-mermaid-\_r_24k\_ .edgeLabel p{background-color:rgb(252, 252, 252);}#chatgpt-mermaid-\_r_24k\_ .edgeLabel rect{opacity:0.5;background-color:rgb(252, 252, 252);fill:rgb(252, 252, 252);}#chatgpt-mermaid-\_r_24k\_ .labelBkg{background-color:rgba(252, 252, 252, 0.5);}#chatgpt-mermaid-\_r_24k\_ .cluster rect{fill:rgb(243, 243, 243);stroke:rgba(0, 0, 0, 0.1);stroke-width:1px;}#chatgpt-mermaid-\_r_24k\_ .cluster text{fill:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24k\_ .cluster span{color:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24k\_ div.mermaidTooltip{position:absolute;text-align:center;max-width:200px;padding:2px;font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";font-size:12px;background:rgb(243, 243, 243);border:1px solid rgba(0, 0, 0, 0.1);border-radius:2px;pointer-events:none;z-index:100;}#chatgpt-mermaid-\_r_24k\_ .flowchartTitleText{text-anchor:middle;font-size:18px;fill:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24k\_ rect.text{fill:none;stroke-width:0;}#chatgpt-mermaid-\_r_24k\_ .icon-shape,#chatgpt-mermaid-\_r_24k\_ .image-shape{background-color:rgb(252, 252, 252);text-align:center;}#chatgpt-mermaid-\_r_24k\_ .icon-shape p,#chatgpt-mermaid-\_r_24k\_ .image-shape p{background-color:rgb(252, 252, 252);padding:2px;}#chatgpt-mermaid-\_r_24k\_ .icon-shape .label rect,#chatgpt-mermaid-\_r_24k\_ .image-shape .label rect{opacity:0.5;background-color:rgb(252, 252, 252);fill:rgb(252, 252, 252);}#chatgpt-mermaid-\_r_24k\_ .label-icon{display:inline-block;height:1em;overflow:visible;vertical-align:-0.125em;}#chatgpt-mermaid-\_r_24k\_ .node .label-icon path{fill:currentColor;stroke:revert;stroke-width:revert;}#chatgpt-mermaid-\_r_24k\_ .node .neo-node{stroke:rgb(83, 154, 248);}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].node rect,#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].cluster rect,#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].node polygon{stroke:url(#chatgpt-mermaid-\_r_24k\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].swimlane.cluster rect{filter:none;}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].node path{stroke:url(#chatgpt-mermaid-\_r_24k\_-gradient);stroke-width:1px;}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].node .outer-path{filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].node .neo-line path{stroke:rgb(83, 154, 248);filter:none;}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].node circle{stroke:url(#chatgpt-mermaid-\_r_24k\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].node circle .state-start{fill:#000000;}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].icon-shape .icon{fill:url(#chatgpt-mermaid-\_r_24k\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24k\_ [data-look="neo"].icon-shape .icon-neo path{stroke:url(#chatgpt-mermaid-\_r_24k\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24k\_ .node text{font-size:14px;font-weight:600;letter-spacing:normal;fill:rgb(0, 79, 153);}#chatgpt-mermaid-\_r_24k\_ .edgeLabels text{font-size:13px;font-weight:600;letter-spacing:-0.08px;fill:rgb(0, 79, 153);}#chatgpt-mermaid-\_r_24k\_ .node tspan[font-weight="normal"],#chatgpt-mermaid-\_r_24k\_ .edgeLabels tspan[font-weight="normal"]{font-weight:600;}#chatgpt-mermaid-\_r_24k\_ .edgeLabel .label rect{opacity:1;rx:13px;ry:13px;fill:rgb(245, 250, 255);stroke:rgb(206, 219, 229);stroke-width:1px;}#chatgpt-mermaid-\_r_24k\_ .node rect,#chatgpt-mermaid-\_r_24k\_ .node circle,#chatgpt-mermaid-\_r_24k\_ .node ellipse,#chatgpt-mermaid-\_r_24k\_ .node polygon,#chatgpt-mermaid-\_r_24k\_ .node path{fill:rgb(229, 243, 255);stroke:rgba(0, 0, 0, 0.1);stroke-width:1px;}#chatgpt-mermaid-\_r_24k\_ .node rect{rx:16px;ry:16px;}#chatgpt-mermaid-\_r_24k\_ .mermaid-decision .label-container{fill:rgb(245, 250, 255);stroke:rgb(206, 219, 229);stroke-dasharray:2,2;}#chatgpt-mermaid-\_r_24k\_ .edgePaths .flowchart-link{stroke:rgb(143, 143, 143);stroke-width:1px;stroke-linecap:round;stroke-linejoin:round;}#chatgpt-mermaid-\_r_24k\_ .marker{fill:rgb(143, 143, 143);stroke:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24k\_ :root{--mermaid-font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";}Iniciar Mini HarnessCarregar configuraçõesAbrir projeto / workspaceVerificar SQLiteDescobrir arquivosAplicar regras de exclusãoCalcular hashesArquivo mudou?Analisar sintaxe e símbolosReutilizar índiceResolver imports e chamadasAtualizar grafo e referênciasGerar / atualizar Project MapWorkspace prontoSimNão

Na primeira abertura, o índice é criado. Nas seguintes, o Harness identifica somente o que mudou.

A verificação incremental funcionará assim:

1. Descobrir arquivos elegíveis.
2. Comparar tamanho e `mtime` para identificar possíveis alterações.
3. Calcular SHA-256 dos arquivos que precisam de verificação.
4. Reindexar os arquivos modificados.
5. Invalidar referências e resumos dependentes.
6. Atualizar o grafo.

Para alterações feitas pelo próprio Harness, a invalidação será imediata. Para alterações externas, podemos utilizar `watchdog` no Windows, complementado por verificações periódicas. O mecanismo não deverá depender exclusivamente de eventos do sistema de arquivos.

### **Fluxo 2 — Execução de uma tarefa**

Exemplo:

> Quero alterar a função create_user para impedir o cadastro de e-mails duplicados.

\#chatgpt-mermaid-\_r_24l\_{font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";font-size:16px;fill:rgb(13, 13, 13);}@keyframes edge-animation-frame{from{stroke-dashoffset:0;}}@keyframes dash{to{stroke-dashoffset:0;}}#chatgpt-mermaid-\_r_24l\_ .edge-animation-slow{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 50s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_24l\_ .edge-animation-fast{stroke-dasharray:9,5!important;stroke-dashoffset:900;animation:dash 20s linear infinite;stroke-linecap:round;}#chatgpt-mermaid-\_r_24l\_ .error-icon{fill:rgb(243, 243, 243);}#chatgpt-mermaid-\_r_24l\_ .error-text{fill:rgb(13, 13, 13);stroke:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24l\_ .edge-thickness-normal{stroke-width:1px;}#chatgpt-mermaid-\_r_24l\_ .edge-thickness-thick{stroke-width:3.5px;}#chatgpt-mermaid-\_r_24l\_ .edge-pattern-solid{stroke-dasharray:0;}#chatgpt-mermaid-\_r_24l\_ .edge-thickness-invisible{stroke-width:0;fill:none;}#chatgpt-mermaid-\_r_24l\_ .edge-pattern-dashed{stroke-dasharray:3;}#chatgpt-mermaid-\_r_24l\_ .edge-pattern-dotted{stroke-dasharray:2;}#chatgpt-mermaid-\_r_24l\_ .marker{fill:rgb(143, 143, 143);stroke:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24l\_ .marker.cross{stroke:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24l\_ svg{font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";font-size:16px;}#chatgpt-mermaid-\_r_24l\_ p{margin:0;}#chatgpt-mermaid-\_r_24l\_ .label{font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";color:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24l\_ .cluster-label text{fill:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24l\_ .cluster-label span{color:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24l\_ .cluster-label span p{background-color:transparent;}#chatgpt-mermaid-\_r_24l\_ .label text,#chatgpt-mermaid-\_r_24l\_ span{fill:rgb(13, 13, 13);color:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24l\_ .node rect,#chatgpt-mermaid-\_r_24l\_ .node circle,#chatgpt-mermaid-\_r_24l\_ .node ellipse,#chatgpt-mermaid-\_r_24l\_ .node polygon,#chatgpt-mermaid-\_r_24l\_ .node path{fill:rgb(222, 234, 251);stroke:rgb(83, 154, 248);stroke-width:1px;}#chatgpt-mermaid-\_r_24l\_ .rough-node .label text,#chatgpt-mermaid-\_r_24l\_ .node .label text,#chatgpt-mermaid-\_r_24l\_ .image-shape .label,#chatgpt-mermaid-\_r_24l\_ .icon-shape .label{text-anchor:middle;}#chatgpt-mermaid-\_r_24l\_ .node .katex path{fill:#000;stroke:#000;stroke-width:1px;}#chatgpt-mermaid-\_r_24l\_ .rough-node .label,#chatgpt-mermaid-\_r_24l\_ .node .label,#chatgpt-mermaid-\_r_24l\_ .image-shape .label,#chatgpt-mermaid-\_r_24l\_ .icon-shape .label{text-align:center;}#chatgpt-mermaid-\_r_24l\_ .node.clickable{cursor:pointer;}#chatgpt-mermaid-\_r_24l\_ .root .anchor path{fill:rgb(143, 143, 143)!important;stroke-width:0;stroke:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24l\_ .arrowheadPath{fill:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24l\_ .edgePath .path{stroke:rgb(143, 143, 143);stroke-width:1px;}#chatgpt-mermaid-\_r_24l\_ .flowchart-link{stroke:rgb(143, 143, 143);fill:none;}#chatgpt-mermaid-\_r_24l\_ .edgeLabel{background-color:rgb(252, 252, 252);text-align:center;}#chatgpt-mermaid-\_r_24l\_ .edgeLabel p{background-color:rgb(252, 252, 252);}#chatgpt-mermaid-\_r_24l\_ .edgeLabel rect{opacity:0.5;background-color:rgb(252, 252, 252);fill:rgb(252, 252, 252);}#chatgpt-mermaid-\_r_24l\_ .labelBkg{background-color:rgba(252, 252, 252, 0.5);}#chatgpt-mermaid-\_r_24l\_ .cluster rect{fill:rgb(243, 243, 243);stroke:rgba(0, 0, 0, 0.1);stroke-width:1px;}#chatgpt-mermaid-\_r_24l\_ .cluster text{fill:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24l\_ .cluster span{color:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24l\_ div.mermaidTooltip{position:absolute;text-align:center;max-width:200px;padding:2px;font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";font-size:12px;background:rgb(243, 243, 243);border:1px solid rgba(0, 0, 0, 0.1);border-radius:2px;pointer-events:none;z-index:100;}#chatgpt-mermaid-\_r_24l\_ .flowchartTitleText{text-anchor:middle;font-size:18px;fill:rgb(13, 13, 13);}#chatgpt-mermaid-\_r_24l\_ rect.text{fill:none;stroke-width:0;}#chatgpt-mermaid-\_r_24l\_ .icon-shape,#chatgpt-mermaid-\_r_24l\_ .image-shape{background-color:rgb(252, 252, 252);text-align:center;}#chatgpt-mermaid-\_r_24l\_ .icon-shape p,#chatgpt-mermaid-\_r_24l\_ .image-shape p{background-color:rgb(252, 252, 252);padding:2px;}#chatgpt-mermaid-\_r_24l\_ .icon-shape .label rect,#chatgpt-mermaid-\_r_24l\_ .image-shape .label rect{opacity:0.5;background-color:rgb(252, 252, 252);fill:rgb(252, 252, 252);}#chatgpt-mermaid-\_r_24l\_ .label-icon{display:inline-block;height:1em;overflow:visible;vertical-align:-0.125em;}#chatgpt-mermaid-\_r_24l\_ .node .label-icon path{fill:currentColor;stroke:revert;stroke-width:revert;}#chatgpt-mermaid-\_r_24l\_ .node .neo-node{stroke:rgb(83, 154, 248);}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].node rect,#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].cluster rect,#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].node polygon{stroke:url(#chatgpt-mermaid-\_r_24l\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].swimlane.cluster rect{filter:none;}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].node path{stroke:url(#chatgpt-mermaid-\_r_24l\_-gradient);stroke-width:1px;}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].node .outer-path{filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].node .neo-line path{stroke:rgb(83, 154, 248);filter:none;}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].node circle{stroke:url(#chatgpt-mermaid-\_r_24l\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].node circle .state-start{fill:#000000;}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].icon-shape .icon{fill:url(#chatgpt-mermaid-\_r_24l\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24l\_ [data-look="neo"].icon-shape .icon-neo path{stroke:url(#chatgpt-mermaid-\_r_24l\_-gradient);filter:drop-shadow( 1px 2px 2px rgba(185,185,185,1));}#chatgpt-mermaid-\_r_24l\_ .node text{font-size:14px;font-weight:600;letter-spacing:normal;fill:rgb(0, 79, 153);}#chatgpt-mermaid-\_r_24l\_ .edgeLabels text{font-size:13px;font-weight:600;letter-spacing:-0.08px;fill:rgb(0, 79, 153);}#chatgpt-mermaid-\_r_24l\_ .node tspan[font-weight="normal"],#chatgpt-mermaid-\_r_24l\_ .edgeLabels tspan[font-weight="normal"]{font-weight:600;}#chatgpt-mermaid-\_r_24l\_ .edgeLabel .label rect{opacity:1;rx:13px;ry:13px;fill:rgb(245, 250, 255);stroke:rgb(206, 219, 229);stroke-width:1px;}#chatgpt-mermaid-\_r_24l\_ .node rect,#chatgpt-mermaid-\_r_24l\_ .node circle,#chatgpt-mermaid-\_r_24l\_ .node ellipse,#chatgpt-mermaid-\_r_24l\_ .node polygon,#chatgpt-mermaid-\_r_24l\_ .node path{fill:rgb(229, 243, 255);stroke:rgba(0, 0, 0, 0.1);stroke-width:1px;}#chatgpt-mermaid-\_r_24l\_ .node rect{rx:16px;ry:16px;}#chatgpt-mermaid-\_r_24l\_ .mermaid-decision .label-container{fill:rgb(245, 250, 255);stroke:rgb(206, 219, 229);stroke-dasharray:2,2;}#chatgpt-mermaid-\_r_24l\_ .edgePaths .flowchart-link{stroke:rgb(143, 143, 143);stroke-width:1px;stroke-linecap:round;stroke-linejoin:round;}#chatgpt-mermaid-\_r_24l\_ .marker{fill:rgb(143, 143, 143);stroke:rgb(143, 143, 143);}#chatgpt-mermaid-\_r_24l\_ :root{--mermaid-font-family:-apple-system-body,ui-sans-serif,-apple-system,system-ui,"Segoe UI",Helvetica,"Apple Color Emoji",Arial,sans-serif,"Segoe UI Emoji","Segoe UI Symbol";}Solicitação do usuárioCriar TaskClassificar tarefaConsultar Project MapLocalizar create_userResolver funções aninhadasExpandir dependênciasResolver imports e tiposEncontrar referências e testesDeduplicar contextoAplicar Context BudgetEnviar pacote ao modeloModelo propõe alteraçãoDiff EngineImpact AnalyzerAplicar alteraçãoAtualizar índiceExecutar testes relacionadosFiltrar resultadosModelo analisa resultadoFinalizar tarefa e salvarmemória

O ponto mais importante é que as etapas E até K serão realizadas pelo Harness.

O modelo não precisa fazer dez chamadas de ferramentas para entender uma função.

### **Fluxo 3 — Correção de erro**

Suponha que um teste produza:

```
AttributeError:
'UserRepository' object has no attribute
'exists_by_email'
```

O Error Context fará:

1. Identificar a exceção.
2. Encontrar o arquivo e a linha.
3. Localizar a função responsável.
4. Verificar a classe envolvida.
5. Consultar seus métodos e referências.
6. Verificar imports e tipos.
7. Recuperar testes relacionados.
8. Construir um pacote de diagnóstico.

Em vez de enviar 500 linhas de terminal ao modelo:

```
ERROR DIAGNOSTIC

TYPE:
AttributeError

LOCATION:
users/service.py:42

SYMBOL:
create_user()

REFERENCE:
UserRepository.exists_by_email()

CLASS:
UserRepository

RELATED METHODS:
- insert()
- find_by_id()

RELATED TEST:
test_create_user_duplicate_email()

POSSIBLE ISSUE:
Referenced method not found in indexed class.

CONFIDENCE:
HIGH
```

O modelo recebe o diagnóstico estruturado e decide como corrigir.

### **Fluxo 4 — Edição e atualização do conhecimento**

Uma alteração bem-sucedida precisa atualizar o conhecimento local.

Exemplo:

```
ALTERED:
users/service.py

INVALIDATE:
- create_user()
- create_user() dependencies
- affected call graph edges
- related summaries

REBUILD:
- updated symbols
- references
- imports
- dependency edges

RECHECK:
- affected tests
- affected modules

PROJECT STATUS:
UP TO DATE
```

Não há necessidade de reindexar todo o repositório a cada edição.

## **6. Como as funcionalidades trabalham juntas**

Esta é uma parte importante do projeto: os módulos não devem operar isoladamente.

Considere um pedido simples:

> Altere `calculate_price()`.

O Harness vai executar uma investigação coordenada:

| Ordem | Funcionalidade        | Resultado                                |
| ----- | --------------------- | ---------------------------------------- |
| 1     | Project Index         | Encontra o símbolo                       |
| 2     | Symbol Reader         | Recupera a função                        |
| 3     | Nested Resolver       | Recupera funções internas                |
| 4     | Dependency Expansion  | Descobre chamadas                        |
| 5     | Import Resolver       | Resolve dependências externas ao arquivo |
| 6     | Call Graph            | Descobre relações de execução            |
| 7     | Reference Finder      | Descobre quem utiliza a função           |
| 8     | Type Resolver         | Recupera tipos utilizados                |
| 9     | Test Resolver         | Localiza testes                          |
| 10    | Context Deduplication | Remove informações repetidas             |
| 11    | Context Budget        | Controla o tamanho final                 |
| 12    | Multi-read            | Entrega tudo em uma operação agrupada    |

É importante distinguir duas coisas:

- `Multi-read` reúne várias leituras em uma única operação do Harness.
- `Dependency Expansion` decide quais leituras são necessárias e como percorrer as dependências.

Assim, uma ferramenta pública pode acionar vários módulos internos sem aumentar a quantidade de mensagens trocadas com o LLM.

## **7. Interface de ferramentas oferecida ao modelo**

Eu evitaria criar 26 ferramentas individuais.

Isso seria um erro: o modelo teria que conhecer muitas operações, escolher a sequência correta e gastar mais tokens com schemas e descrições.

As 26 funcionalidades devem existir internamente, mas o modelo deve enxergar um conjunto menor de ferramentas de alto nível.

Minha proposta:

| Ferramenta            | O que resolve                                                 |
| --------------------- | ------------------------------------------------------------- |
| `project_overview`    | Project Map e visão do projeto                                |
| `search_code`         | Symbol Search e Semantic Search                               |
| `read_symbol_context` | Symbol Reader, Nested Resolver, Imports, Types e Dependencies |
| `read_many`           | Multi-read                                                    |
| `find_references`     | Reference Finder e Call Graph                                 |
| `analyze_impact`      | Impact Analyzer                                               |
| `apply_patch`         | Diff Engine e edição                                          |
| `run_related_tests`   | Test Resolver e Targeted Testing                              |
| `inspect_error`       | Error Context                                                 |
| `read_artifact`       | Recuperação de resultados grandes armazenados localmente      |

Eu manteria `run_command` como uma ferramenta separada e sujeita à política de autorização.

### **Exemplo de chamada interna**

O modelo solicita:

```
{
  "symbol": "calculate_price",
  "depth": 2,
  "include_nested": true,
  "include_dependencies": true,
  "include_references": true,
  "include_types": true,
  "include_tests": true,
  "max_tokens": 7000
}
```

O Harness executa internamente:

```
read_symbol_context()
    |
    +-- find_symbol()
    |
    +-- resolve_nested()
    |
    +-- resolve_imports()
    |
    +-- expand_dependencies()
    |
    +-- resolve_types()
    |
    +-- find_references()
    |
    +-- get_related_tests()
    |
    +-- deduplicate()
    |
    +-- apply_budget()
    |
    +-- return_context()
```

Uma única operação entrega um contexto completo, deduplicado e limitado.

**Essa é provavelmente a ferramenta mais importante de todo o Harness.**

## **8. Gestão de contexto, cache e tokens**

Essa camada merece um tratamento especial porque você já identificou, na atividade do OpenRouter, que o contexto cresce bastante durante uma sessão.

Existem quatro mecanismos diferentes que precisam trabalhar juntos.

### **8.1. Context Budget**

O Context Budget não deve ser simplesmente um limite máximo de tokens.

Ele deve dividir o orçamento entre os elementos necessários para resolver uma tarefa.

Minha configuração inicial seria:

```
context:
  max_context_tokens: 24000

  allocation:
    system_and_tools: 0.10
    project_context: 0.05
    target_code: 0.30
    dependencies: 0.20
    tests_and_types: 0.15
    task_history: 0.10
    reserve: 0.10

  dependency:
    max_depth: 2
    include_nested: true
    max_symbols: 40

  deduplication:
    enabled: true

  compaction:
    trigger_ratio: 0.70
```

Esses valores são pontos iniciais configuráveis, não limites universais.

O Harness deve priorizar a função-alvo e preservar definições completas quando possível. Se o orçamento não comportar tudo, deve reduzir a quantidade de dependências indiretas, não cortar arbitrariamente o código principal.

A estimativa de tokens precisa ser específica ao modelo quando houver tokenizer disponível. Caso contrário, usamos uma estimativa conservadora. Depois da requisição, o Token Tracker substitui a estimativa pelos números reais retornados pelo provedor.

### **8.2. Cache em três níveis**

L1 — Cache em memória

**Runtime Cache**

Índice de símbolos carregado, arquivos recentemente lidos, dependências resolvidas e resultados intermediários.

L2 — Cache SQLite

**Persistent Cache**

Project Map, resumos, relações, hashes, testes e resultados de análise.

L3 — Cache do provedor

**Prompt Cache**

Prefixos de contexto reutilizados pelo modelo no endpoint do provedor.

Os três não devem ser confundidos:

- L1 economiza processamento local.
- L2 economiza processamento local e chamadas desnecessárias ao modelo.
- L3 reduz o custo de tokens repetidos quando o provedor consegue reutilizar o prefixo.

Para L3, manteremos System Prompt, schemas das ferramentas e início da conversa estáveis. O `session_id` será mantido durante a execução e enviado ao OpenRouter, que o utiliza como chave de roteamento persistente para favorecer o mesmo provedor.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://openrouter.ai\&sz=32)

OpenRouter+1



### **8.3. Context Compaction**

Não quero que a compactação simplesmente pegue as últimas mensagens e peça ao modelo para resumi-las.

Ela deve preservar o estado de engenharia.

Exemplo:

```
TASK STATE

OBJECTIVE:
Implementar validação de e-mail duplicado.

COMPLETED:
- Localizada create_user()
- Identificada UserRepository
- Alterado service.py
- Teste unitário aprovado

CURRENT ARCHITECTURE:
- FastAPI
- Repository Pattern
- SQLAlchemy

DECISIONS:
- Validação deve acontecer antes do INSERT.
- Utilizar exists_by_email().

FILES MODIFIED:
- users/service.py
- users/repository.py

OPEN ISSUES:
- Nenhum

LAST TEST RESULT:
8 passed
```

A compactação deverá:

1. Salvar o estado da tarefa no SQLite.
2. Preservar resultados importantes.
3. Eliminar mensagens antigas redundantes.
4. Manter chamadas e respostas de ferramentas consistentes.
5. Abrir um novo ciclo de conversa com o estado resumido.
6. Manter as definições estáveis do agente.
7. Iniciar um novo identificador de sessão de roteamento para esse novo ciclo.

Não compactar uma conversa enquanto houver uma sequência de tool calls sem seus respectivos resultados.

### **8.4. Summary Cache**

Este cache é diferente da memória da conversa.

Imagine que o arquivo `users/service.py` tenha 300 linhas e dez funções.

O Harness gera resumos estruturais:

```
create_user:
  inputs: UserCreate
  returns: User
  calls:
    - validate_user
    - save_user

update_user:
  inputs: UserUpdate
  returns: User
  calls:
    - find_by_id
    - save_user
```

Se apenas `create_user()` mudar, o Harness invalida seu resumo e os relacionamentos afetados, mas não precisa recriar o resumo de `update_user()`.

A chave do cache deve incluir:

- Hash do trecho de origem.
- Identificador do símbolo.
- Versão do formato do resumo.
- Modelo utilizado, se houver geração por IA.

**Importante:** summaries estruturais podem ser gerados sem modelo. A IA só deve ser utilizada para resumos semânticos que tragam valor adicional.

## **9. Model Router e Session Manager**

Aqui existe uma decisão estratégica importante.

O Model Router não deve trocar de modelo a cada chamada de ferramenta.

Isso poderia destruir a continuidade do raciocínio e perder o cache quente do provedor.

Minha proposta é selecionar um modelo por tarefa.

| Categoria                          | Executor                            |
| ---------------------------------- | ----------------------------------- |
| Indexação e pesquisa estrutural    | Local                               |
| Busca textual                      | SQLite FTS5                         |
| Leitura e expansão de dependências | Local                               |
| Resumo de arquivos                 | Modelo econômico, quando necessário |
| Implementação simples              | Modelo econômico de código          |
| Refatoração complexa               | Modelo principal                    |
| Arquitetura e problemas difíceis   | Modelo de maior capacidade          |

A seleção inicial pode ser feita por regras determinísticas, sem chamar outro LLM para escolher o modelo.

Exemplo:

```
models:
  default: deepseek/deepseek-v4.1-flash-1214

  routing:
    simple_edit: deepseek/deepseek-v4.1-flash-1214
    summarization: deepseek/deepseek-v4.1-flash-1214
    complex_debug: glm-model-id
    architecture: kimi-model-id

  session:
    sticky: true
    keep_model_per_task: true
```

Os identificadores acima são ilustrativos, e os modelos alternativos devem ser preenchidos com IDs reais disponíveis no OpenRouter.

### **Session Manager**

Eu separaria quatro identificadores:

| ID                   | Finalidade                                                   |
| -------------------- | ------------------------------------------------------------ |
| `project_id`         | Identificar o projeto                                        |
| `task_id`            | Identificar uma tarefa                                       |
| `session_id`         | Manter a afinidade do roteamento                             |
| `conversation_epoch` | Identificar um ciclo de contexto antes/depois da compactação |

Exemplo:

```
PROJECT: mazul-01
TASK: task-103
SESSION: mh-mazul-01-task-103-e1
EPOCH: 1
MODEL: deepseek-v4.1-flash-1214
```

Quando compactar:

```
PROJECT: mazul-01
TASK: task-103
SESSION: mh-mazul-01-task-103-e2
EPOCH: 2
MODEL: deepseek-v4.1-flash-1214
```

A requisição usa o identificador de sessão correspondente a essa execução.

O OpenRouter documenta o uso de `session_id` como chave de sticky routing e aceita até 256 caracteres.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://openrouter.ai\&sz=32)

Documentation+1



### **Token Tracker**

Cada chamada deverá gerar um registro independente:

```
{
  "task_id": "task-103",
  "session_id": "mh-mazul-01-task-103-e1",
  "model": "deepseek/deepseek-v4.1-flash-1214",
  "provider": "relace",
  "input_tokens": 120000,
  "cached_tokens": 110000,
  "output_tokens": 1800,
  "reasoning_tokens": 900,
  "latency_ms": 3200,
  "cost_usd": 0.0021
}
```

Os valores são apenas ilustrativos.

Também registraria `cache_write_tokens` e `cache_discount` quando disponíveis.

O custo efetivamente informado pela plataforma deverá ser a referência para o relatório financeiro, não uma multiplicação fixa de tokens por preço de catálogo. Sua análise anterior demonstrou por que essa distinção é importante.

## **10. Semantic Search: como implementar sem encarecer o sistema**

Não começaria com embeddings.

Primeiro usaria SQLite FTS5 para:

- Nomes de funções.
- Assinaturas.
- Docstrings.
- Comentários relevantes.
- Nomes de módulos.
- Resumos armazenados.
- Referências e identificadores.

Depois implementaria uma interface:

```
class SearchBackend:    def search(self, query, scope=None, limit=20):        ...
```

A primeira implementação seria lexical e estrutural.

A segunda adicionaria busca vetorial:

```
Query
  |
  v
Embedding
  |
  v
Vector Search
  |
  v
Symbol Candidates
  |
  v
Reranking
  |
  v
Relevant Code Blocks
```

Nesse estágio, podemos utilizar embeddings locais ou API.

Eu só acrescentaria essa camada depois de medir as limitações da busca lexical. Nem toda busca por código necessita de embeddings.

A documentação do SQLite FTS5 permite busca por termos, prefixos, frases e combinações booleanas, uma excelente base para a primeira etapa.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://www.sqlite.org\&sz=32)

SQLite



## **11. Estratégia específica para Windows**

A aplicação será construída para funcionar diretamente no Windows 10/11, sem exigir Docker, WSL ou Linux.

### **Tecnologias e dependências**

| Tecnologia                                       | Utilização                     | Fase     |
| ------------------------------------------------ | ------------------------------ | -------- |
| Python 3.11+                                     | Runtime                        | Inicial  |
| `ast`                                            | Parsing Python                 | Inicial  |
| `sqlite3`                                        | Banco local                    | Inicial  |
| `openai`                                         | Comunicação OpenRouter         | Inicial  |
| `python-dotenv`                                  | Configuração                   | Inicial  |
| `pytest`                                         | Testes                         | Inicial  |
| `watchdog`                                       | Monitoramento de alterações    | Segunda  |
| `tree-sitter`                                    | Parsing multilíngue            | Segunda  |
| `tree-sitter-language-pack` ou grammars oficiais | Gramáticas                     | Segunda  |
| `pyright`                                        | Análise de tipos mais profunda | Segunda  |
| `embeddings`                                     | Busca semântica                | Terceira |

O Tree-sitter possui bindings Python e wheels pré-compilados para plataformas comuns, tornando-o uma opção viável no Windows.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://tree-sitter.github.io\&sz=32)

py-tree-sitter 0.27.0 documentation+1



### **Convenções importantes**

**1. Caminhos**

Armazenar caminhos relativos com `/` no banco e nos parâmetros das ferramentas:

```
src/users/service.py
```

O Python converte internamente para os caminhos nativos usando `pathlib`.

**2. Processos**

Executar testes usando:

```
[    sys.executable,    "-m",    "pytest",    "tests/test_users.py"]
```

Com `shell=False`.

Isso evita depender do PowerShell para operações normais de teste e reduz problemas com espaços nos caminhos.

**3. Monitoramento**

Utilizar eventos de arquivos para atualizar o índice quando o código mudar externamente.

**4. Segurança**

O workspace terá um caminho raiz definido. Nenhuma operação de leitura, gravação ou aplicação de patch poderá sair desse espaço, inclusive através de symlinks e junctions.

Comandos arbitrários devem possuir política de autorização separada. `--auto` não será tratado como sandbox: execução de código e comandos de terminal exigem isolamento adicional para proteção real.

**5. SQLite**

O índice fica dentro de `.mini-harness/`, separado do código do projeto.

Um único escritor coordenado será suficiente inicialmente. Não precisamos de infraestrutura de banco externa.

# **12. Ordem de implementação e prioridades**

Não recomendo construir tudo simultaneamente. Algumas funcionalidades dependem de outras e construir fora de ordem significa refazer módulos.

Esta é a sequência que adotaria:

**Fase 0 — Fundação**

Obrigatória

Configuração, persistência, logs e comunicação.

- Config Manager
- SQLite e schema inicial
- Workspace Manager
- OpenRouter Adapter
- Session Manager
- Token Tracker básico
- Agent Runtime
- Tool Registry e Dispatcher\

  Resultado: um agente estável, com sessões e telemetria.

**Fase 1 — Code Intelligence**

Maior prioridade

Construir o conhecimento estrutural do projeto.

- Project Index
- Symbol Reader
- Nested Function Resolver
- Import Resolver
- Reference Finder
- Call Graph
- Type Resolver inicial
- Change-aware Index
- Project Map\

  Resultado: o Harness entende a estrutura do código sem chamar IA.

**Fase 2 — Context Intelligence**

Maior economia de tokens

Construir o mecanismo inteligente de recuperação de contexto.

- Dependency Expansion
- Multi-read
- Context Builder
- Context Budget
- Context Deduplication
- Tool Output Filter
- Summary Cache\

  Resultado: o modelo recebe somente o código necessário, com dependências resolvidas.

**Fase 3 — Editing & Validation**

- Diff Engine
- Impact Analyzer
- Test Resolver
- Targeted Testing
- Error Context

Resultado: agente consegue implementar, validar e corrigir alterações com precisão.

**Fase 4 — Memory & Model Optimization**

- Task Memory
- Context Compaction
- Model Router
- Otimização de sessões e cache
- Métricas de custo por tarefa

Resultado: sessões longas e econômicas, com continuidade entre tarefas.

**Fase 5 — Inteligência avançada**

- Tree-sitter multilíngue
- Semantic Search
- Embeddings e reranking opcionais
- Integração LSP
- Resolução semântica avançada de tipos e referências

Resultado: suporte a repositórios grandes e múltiplas linguagens.

A ordem é intencional: o Context Intelligence depende de um índice confiável. O Impact Analyzer depende do grafo. O Test Resolver depende dos símbolos e referências. E a compactação precisa de uma Task Memory confiável.

Não adianta desenvolver um sistema sofisticado de memória se o Harness ainda não sabe quais funções existem no projeto.

# **13. O que deve ser testado antes de considerar cada fase concluída?**

Eu criaria um projeto de testes próprio chamado `harness_bench`.

Precisamos medir não apenas se o agente responde corretamente, mas se ele está economizando recursos.

| Cenário de teste       | Resultado esperado                                        |
| ---------------------- | --------------------------------------------------------- |
| Indexar projeto Python | Símbolos e arquivos corretamente registrados              |
| Alterar um arquivo     | Somente unidades afetadas reindexadas                     |
| Ler função aninhada    | Corpo principal e funções internas recuperados            |
| Expandir dependências  | Grafo percorrido até a profundidade configurada           |
| Resolver imports       | Módulos locais associados corretamente                    |
| Localizar referências  | Ocorrências e confiança registradas                       |
| Montar contexto        | Nenhuma definição duplicada                               |
| Aplicar orçamento      | Limite respeitado ou omissões explicitadas                |
| Editar função          | Apenas o bloco pretendido alterado                        |
| Detectar impacto       | Chamadores e testes potencialmente afetados identificados |
| Executar testes        | Resultados e códigos de saída registrados                 |
| Compactar conversa     | Objetivo, decisões e pendências preservados               |
| Trocar de modelo       | Nova sessão registrada e custos separados                 |

### **Métricas de desempenho**

O Harness precisa ter um benchmark que compare duas estratégias:

**Agente tradicional**

# **500k**

Tokens de contexto enviados em uma tarefa hipotética

Leitura ampla e investigação pelo modelo.

**Mini Harness**

# **8k**

Meta hipotética para a mesma tarefa

Índice, dependências e contexto selecionado.

Esses números são uma meta de benchmark, não um resultado medido. A qualidade deve ser avaliada junto com a economia: não adianta mandar poucos tokens e omitir uma dependência importante.

Eu registraria:

- Tokens de contexto por tarefa.
- Tokens novos e cached.
- Quantidade de chamadas ao modelo.
- Quantidade de chamadas de ferramentas.
- Tempo gasto em processamento local.
- Tempo total da tarefa.
- Custo efetivo.
- Taxa de tarefas concluídas corretamente.
- Quantidade de correções necessárias.

Uma métrica especialmente boa será:

\\[ \text{Eficiência} = \frac{\text{Tarefas concluídas corretamente}} {\text{Custo total em dólares}} \\]

Isso permite comparar GLM, Kimi e DeepSeek usando exatamente o mesmo benchmark.

# **14. Decisões técnicas que eu fecharia agora**

Para evitar que o projeto fique excessivamente complexo, estas seriam minhas decisões iniciais:

| Decisão              | Escolha                                            |
| -------------------- | -------------------------------------------------- |
| Linguagem do Harness | Python                                             |
| Sistema operacional  | Windows 10/11                                      |
| Arquitetura          | Monolito modular                                   |
| Banco                | SQLite                                             |
| Parser inicial       | Python AST                                         |
| Parser futuro        | Tree-sitter                                        |
| Busca inicial        | SQLite FTS5                                        |
| Busca semântica      | Embeddings opcionais                               |
| Provider inicial     | OpenRouter                                         |
| Interface            | Terminal                                           |
| Comunicação          | SDK OpenAI compatível                              |
| Controle de contexto | Context Manager próprio                            |
| Memória              | SQLite + arquivos locais                           |
| Edição               | Patches e diffs                                    |
| Testes               | Pytest inicialmente                                |
| Execução de comandos | subprocess com controle de autorização             |
| Concorrência         | Síncrona inicialmente, paralelismo seletivo depois |

Para o suporte de tipos, eu não tentaria implementar um compilador próprio. Começaria com análise de AST e anotações, e depois permitiria consultas a um servidor de linguagem, como Pyright, para aprofundar a resolução.&#x20;

[image](https://www.google.com/s2/favicons?domain=https://github.com\&sz=32)

GitHub



# **15. Minha recomendação: qual deve ser o primeiro produto funcional?**

Eu construiria uma versão intermediária chamada **Mini Harness Core**.

Não seria ainda o agente completo. Seria um motor de compreensão de código com uma interface de terminal para testar suas funcionalidades.

**Mini Harness Core**

Primeiro marco

# **Code Context Engine**

O motor que conhece o projeto e sabe montar contextos para modelos.

**Comandos locais iniciais**

```
python -m mini_harness index .
python -m mini_harness map
python -m mini_harness search "create_user"
python -m mini_harness symbol "create_user"
python -m mini_harness context "create_user"
python -m mini_harness references "create_user"
python -m mini_harness stats
```

**O resultado do comando&#x20;**`context`

```
SYMBOL: create_user

SOURCE FILE: users/service.py
NESTED FUNCTIONS: 2
DIRECT DEPENDENCIES: 4
INDIRECT DEPENDENCIES: 7
IMPORTS RESOLVED: 5
RELATED TYPES: 3
REFERENCES: 8
RELATED TESTS: 4

CONTEXT BUDGET: 7000
ESTIMATED TOKENS: 5840
DUPLICATED SYMBOLS: 0

STATUS: READY
```

Depois, conectamos esse motor ao DeepSeek pelo OpenRouter.

Assim conseguimos testar primeiro se a inteligência estrutural funciona corretamente, antes de envolver o comportamento variável de um LLM.

**Eu não começaria pelo Model Router, embeddings ou agentes paralelos. Começaria pelo Project Index, Symbol Reader, Dependency Expansion e Context Builder.** Esses quatro componentes são a fundação de quase todo o restante.

O que estamos construindo, na prática, é um agente em que a IA não precisa conhecer o repositório inteiro: ela consulta uma camada local de engenharia de código que já sabe onde está cada coisa.

Essa é a decisão arquitetural que eu preservaria em todas as versões futuras do Mini Harness.