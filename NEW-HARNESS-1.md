O que você está procurando é algo mais interessante do que simplesmente diminuir o tamanho do histórico: é criar um **motor de inteligência de código dentro do Harness**, que faça uma parte do trabalho de investigação que normalmente seria delegada ao LLM.

A ideia central é:

**O modelo não deveria precisar ler 20 arquivos para descobrir como uma função funciona. O próprio Harness deveria saber localizar a função, descobrir suas dependências e entregar somente o contexto necessário.**

Isso pode melhorar simultaneamente:

- Custo por tarefa.
- Quantidade de tokens enviados.
- Velocidade de resposta.
- Precisão nas alterações.
- Capacidade de trabalhar em projetos grandes.
- Qualidade do contexto recebido pelo modelo.

Eu dividiria as funcionalidades em oito grupos.

# **1. Inteligência estrutural do código**

Este é o grupo que considero mais importante para começar.

O Harness precisa entender a estrutura do código antes mesmo de chamar o modelo.

## **1.1. Indexador de símbolos**

Prioridade máxima

Em vez de ler arquivos inteiros, o Harness mantém um índice de tudo que existe no projeto.

Exemplo:

```
src/
├── users/
│   ├── controller.py
│   │   ├── create_user()
│   │   ├── update_user()
│   │   └── delete_user()
│   │
│   ├── service.py
│   │   ├── validate_user()
│   │   ├── normalize_user()
│   │   └── save_user()
│   │
│   └── repository.py
│       ├── insert()
│       ├── update()
│       └── find_by_id()
│
└── database/
    └── connection.py
        └── get_connection()
```

O Harness conhece:

- Nome de funções e classes.
- Arquivo onde estão.
- Linhas inicial e final.
- Assinaturas e parâmetros.
- Imports.
- Relacionamento entre funções.
- Heranças.
- Funções aninhadas.

**Caso de uso:**

Você pede:

```
Altere a validação de usuários.
```

Em vez de ler o projeto inteiro, o Harness pesquisa no índice e identifica as funções relevantes.

O LLM recebe um mapa pequeno e pode pedir a definição exata da função.

**Economia:** evita enviar arquivos inteiros para encontrar uma única função.

## **1.2. Leitura inteligente de funções e dependências**

Prioridade máxima

Esta é exatamente a funcionalidade que você mencionou.

Imagine:

```
def create_user(data):    validated = validate_user(data)    normalized = normalize_user(validated)    result = save_user(normalized)    return format_response(result)
```

O modelo precisa entender `create_user`.

Mas ela depende de quatro outras funções.

O Harness deveria descobrir automaticamente essas dependências e entregar:

```
SYMBOL: create_user

FILE: users/service.py
LINES: 10-20

DEPENDENCIES:

1. validate_user()
   users/validation.py:15-35

2. normalize_user()
   users/normalization.py:5-18

3. save_user()
   users/repository.py:40-60

4. format_response()
   users/serializer.py:12-25
```

E depois retornar o código dessas funções, sem exigir que o modelo solicite individualmente cada arquivo.

Eu criaria uma ferramenta chamada:

```
read_symbol_context(    symbol="create_user",    depth=2,    include_nested=True,    include_dependencies=True,    max_tokens=6000)
```

O Harness resolveria a árvore de dependências automaticamente.

Uma observação importante: profundidade 2 significa que ele investiga as chamadas diretas e mais um nível de chamadas. Não significa que ele precisa ler tudo recursivamente.

Isso precisa ter limite de profundidade, deduplicação e orçamento de tokens.

## **1.3. Leitura de funções aninhadas (Nested Functions)**

Prioridade máxima

Uma função pode conter outras funções dentro dela:

```
def process_order(order):    def validate():        return order["id"] is not None    def calculate():        return order["price"] * order["quantity"]    if validate():        return calculate()
```

O Harness deveria reconhecer que `validate()` e `calculate()` pertencem a `process_order()`.

Assim, uma única chamada:

```
read_symbol_context("process_order")
```

pode trazer:

- A função principal.
- As funções internas utilizadas.
- As variáveis externas capturadas.
- As chamadas feitas por essas funções.
- O contexto lexical necessário para interpretar closures.

Isso é importante porque uma função isolada nem sempre representa uma unidade lógica completa.

A mesma funcionalidade pode trabalhar com métodos internos, decorators, closures e classes aninhadas.

## **1.4. Call Graph — grafo de chamadas**

Prioridade máxima

O Harness cria um grafo mostrando quem chama quem.

**Exemplo: fluxo de criação de usuário**

**create_user()**

**validate_user()**

**normalize_user()**

**save_user()**

**format_response()**

Casos de uso:

- Descobrir o que uma função executa.
- Encontrar dependências indiretas.
- Identificar funções compartilhadas.
- Descobrir impactos de uma alteração.
- Evitar modificar uma função sem compreender quem depende dela.

O Harness consegue fazer boa parte disso sem chamar IA.

## **1.5. Reverse Call Graph — quem utiliza essa função?**

Imagine que você pretende alterar:

```
normalize_user()
```

O Harness procura todos os lugares que utilizam essa função.

Resultado:

```
normalize_user()

USADA POR:

users/service.py
  create_user()

admin/service.py
  update_admin()

auth/register.py
  register_account()

tests/test_users.py
  test_create_user()
```

**Caso de uso:** antes de alterar uma função compartilhada, descobrir quem pode ser afetado.

Isso economiza tokens porque elimina a necessidade de pedir ao LLM que procure referências manualmente.

## **1.6. Type Resolver**

O Harness identifica tipos e estruturas de dados.

Por exemplo:

```
def create_user(data: UserCreate) -> User:    ...
```

Ele pode buscar automaticamente:

- `UserCreate`
- `User`
- Enums utilizados.
- Dataclasses.
- Interfaces.
- Protocols.
- Tipos de retorno.

Isso é particularmente útil em Rust, TypeScript e Python com type hints.

Não é necessário mandar todo o arquivo de modelos. Somente as definições efetivamente utilizadas.

# **2. Leitura e recuperação inteligente de contexto**

Aqui entram mecanismos que evitam carregar conteúdo desnecessário.

| Funcionalidade       | O que faz                                | Caso de uso                         |
| -------------------- | ---------------------------------------- | ----------------------------------- |
| Symbol Reader        | Lê uma função específica                 | Alterar uma função                  |
| Class Reader         | Lê uma classe e seus métodos relevantes  | Alterar uma classe                  |
| Dependency Expansion | Carrega dependências automaticamente     | Entender uma execução               |
| Import Resolver      | Resolve imports locais                   | Entender dependências entre módulos |
| Reference Finder     | Encontra referências                     | Avaliar impacto                     |
| Call Hierarchy       | Expõe chamadas anteriores e posteriores  | Depurar fluxo                       |
| Test Resolver        | Encontra testes relacionados             | Corrigir bugs                       |
| Interface Resolver   | Encontra implementações de uma interface | Alterar contratos                   |
| Config Resolver      | Localiza configurações utilizadas        | Modificar parâmetros                |
| Schema Resolver      | Localiza estruturas de dados             | Alterar banco ou API                |

## **2.1. Leitura por intervalo de linhas**

Não é necessário sempre enviar um arquivo inteiro.

Exemplo:

```
read_range(    path="users/service.py",    start_line=100,    end_line=150)
```

Pode ser combinado automaticamente com as funções dependentes.

## **2.2. Leitura de bloco lógico**

Esta é ainda melhor.

Em vez de solicitar linhas, o Harness permite:

```
read_block(    path="users/service.py",    symbol="create_user")
```

Ele identifica exatamente os limites da função, inclusive quando existe código aninhado.

A vantagem é não depender de números de linhas que mudam a cada edição.

## **2.3. Context Expansion automático**

Uma funcionalidade que eu considero fundamental.

Quando o Harness detecta que uma função depende de outras funções locais, ele expande o contexto automaticamente.

Exemplo:

```
Modelo solicitou:
read_symbol("create_user")

Harness executa internamente:

1. Localiza create_user
2. Identifica chamadas
3. Resolve funções locais
4. Identifica funções aninhadas
5. Resolve imports necessários
6. Remove duplicações
7. Aplica limite de tokens
8. Devolve contexto agrupado
```

O modelo não precisa decidir se deve fazer mais cinco chamadas de leitura.

**Uma chamada de ferramenta pode fazer todo esse trabalho deterministicamente.**

# **3. Inteligência de alterações e edição de código**

Outra grande fonte de economia é evitar que o modelo reescreva arquivos enormes.

## **3.1. Diff-based Editing**

Prioridade máxima

Em vez de pedir ao modelo o conteúdo completo de um arquivo, permita que ele faça modificações específicas.

Exemplo:

```
edit_symbol(    symbol="create_user",    operation="replace",    new_content="...")
```

O Harness localiza a função e substitui apenas aquele bloco.

Resultado:

```
 def create_user(data):
-    return save_user(data)
+    validated = validate_user(data)
+    return save_user(validated)
```

Vantagens:

- Menos tokens de saída.
- Menos risco de destruir conteúdo existente.
- Diff verificável.
- Alterações menores.
- Facilidade para desfazer.

## **3.2. Patch Engine**

O modelo pode devolver um patch no formato estruturado:

```
{
  "file": "users/service.py",
  "edits": [
    {
      "start_line": 10,
      "end_line": 15,
      "replacement": "..."
    }
  ]
}
```

O Harness valida as alterações e aplica o patch.

É melhor do que pedir para o modelo gerar 800 linhas novamente para mudar 5.

## **3.3. Change Impact Analyzer**

Antes de aplicar uma alteração, o Harness calcula:

- Quantas funções dependem dela.
- Quantos arquivos podem ser afetados.
- Quais interfaces podem ser quebradas.
- Quais testes precisam ser executados.

Exemplo:

```
ALTERAÇÃO: normalize_user()

IMPACT:

4 arquivos afetados
7 funções dependentes
3 testes relacionados

Risco: MÉDIO
```

O LLM recebe um resumo do impacto, e não precisa descobrir tudo sozinho.

## **3.4. Unchanged File Detection**

O Harness mantém hashes dos arquivos.

Se um arquivo não mudou, ele não precisa ser reindexado.

Exemplo:

```
users/service.py

HASH ATUAL: abc123
HASH INDEXADO: abc123

STATUS: UNCHANGED
```

Isso economiza processamento local e evita trabalho repetido.

Importante: o hash local não reduz automaticamente os tokens enviados à API. A economia vem de reutilizar o índice e não precisar reenviar conteúdo já conhecido pelo modelo.

# **4. Testes e depuração inteligentes**

Aqui podemos reduzir bastante as iterações desnecessárias do agente.

| Funcionalidade       | O que faz                                            | Exemplo de uso                      |
| -------------------- | ---------------------------------------------------- | ----------------------------------- |
| Test Resolver        | Encontra testes de uma função                        | Alterar `create_user()`             |
| Test Selection       | Executa apenas testes relacionados                   | Evitar rodar tudo                   |
| Error Context        | Interpreta stack trace e localiza o código envolvido | Corrigir exceções                   |
| Failure Grouping     | Agrupa erros semelhantes                             | 20 testes com a mesma falha         |
| Regression Detection | Compara resultados antes/depois                      | Evitar regressões                   |
| Auto Retry           | Tenta novamente após erro de ferramenta              | Corrigir comando inválido           |
| Test Summary         | Retorna somente falhas e resumo                      | Evitar despejar logs enormes        |
| Import Checker       | Detecta imports quebrados                            | Validar alterações                  |
| Syntax Checker       | Verifica sintaxe sem chamar IA                       | Detectar erros básicos              |
| Static Analysis      | Executa linters e analisadores                       | Encontrar problemas antecipadamente |

## **4.1. Stack Trace Resolver**

Imagine que acontece:

```
File "users/service.py", line 45
    result = repository.insert(data)

File "database/connection.py", line 30
    connection.execute(query)
```

O Harness automaticamente:

1. Identifica os arquivos e linhas.
2. Localiza as funções envolvidas.
3. Expande as dependências.
4. Recupera o contexto da exceção.
5. Envia somente os blocos relevantes ao modelo.

O modelo não precisa pesquisar o projeto inteiro para compreender o erro.

## **4.2. Test Selection inteligente**

Imagine um projeto com 3.000 testes.

Você altera `users/service.py`.

Em vez de executar todos, o Harness encontra os testes associados às funções alteradas.

Pode selecionar:

- Testes que chamam diretamente a função.
- Testes das funções dependentes.
- Testes relacionados aos módulos afetados.
- Testes de integração relevantes.

Isso economiza tempo de execução e reduz a quantidade de logs que precisa chegar ao modelo.

# **5. Compressão inteligente de contexto**

Este grupo é especialmente importante considerando seus 165 milhões de tokens de input observados no OpenRouter.

## **5.1. Project Map**

O Harness gera uma visão resumida do projeto.

Exemplo:

```
PROJECT: Mazul

LANGUAGES:
Python, TypeScript, Rust

MODULES:
api
auth
database
workflows
storage
users

DEPENDENCIES:
api -> auth
api -> users
users -> database
workflows -> storage

ENTRY POINTS:
main.py
server.py

TESTS:
tests/
```

Esse mapa funciona como uma visão geral reutilizável.

Em vez de ler 200 arquivos, o modelo começa entendendo a arquitetura.

## **5.2. Symbol Summary Cache**

O Harness gera resumos pequenos de funções e classes, utilizando primeiro informações determinísticas:

```
FUNCTION: create_user

INPUT:
UserCreate

OUTPUT:
User

CALLS:
validate_user
normalize_user
save_user

CALLED BY:
register_account

SIDE EFFECTS:
Database write
```

Esses resumos podem ser armazenados em SQLite.

Quando o arquivo não muda, o resumo continua válido.

Quando muda, apenas a unidade alterada precisa ser reindexada.

Uma evolução seria gerar resumos semânticos com um modelo barato, mas armazená-los associados ao hash da função. Assim, a mesma função não precisaria ser resumida repetidamente.

## **5.3. Context Budget Manager**

Prioridade máxima

Cada ferramenta recebe um orçamento de tokens.

Exemplo:

| Conteúdo             | Orçamento |
| -------------------- | --------- |
| Função principal     | 2.000     |
| Dependências diretas | 2.000     |
| Tipos utilizados     | 1.000     |
| Testes relevantes    | 1.000     |
| Total                | 6.000     |

Se o contexto ultrapassar o limite, o Harness decide deterministicamente o que priorizar.

Ordem sugerida:

1. Código diretamente alterado.
2. Funções chamadas diretamente.
3. Tipos e interfaces necessários.
4. Testes relacionados.
5. Dependências indiretas.
6. Documentação adicional.

Não deve truncar a função principal no meio para economizar tokens. É melhor remover dependências menos importantes e sinalizar o que ficou de fora.

## **5.4. Context Deduplication**

Se várias funções utilizam a mesma dependência, não é necessário enviá-la repetidamente dentro do mesmo pacote de contexto.

Exemplo:

```
create_user() -> validate_email()
update_user() -> validate_email()
register_user() -> validate_email()
```

A função `validate_email()` deve aparecer uma única vez no contexto combinado.

## **5.5. Task Memory**

Ao concluir uma tarefa, o Harness guarda um estado compacto:

```
TASK: Criar API de usuários

CONCLUÍDO:
- Controller criado
- Service criado
- Repository criado

DECISÕES:
- FastAPI
- SQLAlchemy
- Pydantic

ARQUIVOS:
- users/controller.py
- users/service.py
- users/repository.py

PENDÊNCIAS:
- Testes de integração
```

Em uma nova etapa, recupera esse estado em vez de enviar toda a conversa anterior.

Isso é particularmente importante para tarefas longas.

# **6. Otimização de ferramentas e chamadas ao modelo**

Nem toda economia está na leitura de código. O próprio protocolo de comunicação pode ser melhorado.

| Funcionalidade           | O que faz                                           | Economia                   |
| ------------------------ | --------------------------------------------------- | -------------------------- |
| Multi-read               | Lê vários arquivos em uma chamada                   | Menos ciclos de ferramenta |
| Multi-symbol             | Recupera várias funções juntas                      | Menos ciclos               |
| Tool Result Reference    | Retorna identificadores em vez de conteúdo repetido | Menos duplicação           |
| Structured Output        | Resultados JSON compactos                           | Menos texto desnecessário  |
| Error Normalizer         | Converte erros extensos em estrutura curta          | Menos tokens               |
| Output Truncation        | Limita logs e resultados enormes                    | Menos contexto             |
| Local Command Filtering  | Filtra stdout e stderr antes de retornar            | Menos tokens               |
| Tool Call Deduplication  | Evita executar leituras idênticas repetidas         | Menos trabalho             |
| Parallel Reads           | Lê dependências independentes simultaneamente       | Menor latência             |
| Tool Schema Optimization | Mantém descrições curtas e estáveis                 | Menos tokens de definição  |

### **Um mecanismo particularmente interessante: Tool Result Reference**

Imagine que o Harness já leu um arquivo de 15 mil linhas.

Em vez de manter esse arquivo inteiro como resultado em todas as chamadas seguintes, ele pode oferecer:

```
FILE_HANDLE: F001
PATH: src/database.py
HASH: abc123
```

Depois:

```
read_handle(    handle="F001",    symbol="Database.insert")
```

O conteúdo permanece local, e o Harness recupera apenas os blocos necessários.

Mas há uma distinção importante: o identificador não faz o LLM lembrar o conteúdo. Se o modelo precisar de detalhes, o Harness ainda terá que fornecer esses detalhes novamente. A vantagem está em não repetir o arquivo inteiro.

# **7. Recursos avançados de inteligência de código**

Aqui estão algumas funcionalidades que eu considero muito interessantes para diferenciar seu Harness de um agente simples.

## **7.1. Semantic Code Search**

Pesquisa por significado, não somente por nome.

Exemplo:

```
Encontre onde o sistema controla o vencimento
de uma assinatura.
```

O Harness procura estruturas relacionadas a:

- Subscription.
- Expiration.
- Billing.
- Renewal.
- Payment status.

Pode combinar busca textual, índice de símbolos e embeddings.

O resultado é uma lista pequena de locais relevantes, sem enviar milhares de linhas.

## **7.2. Architecture Dependency Analyzer**

Descobre dependências entre módulos e camadas.

Exemplo:

```
API
 ├── AUTH
 ├── USERS
 └── BILLING

USERS
 └── DATABASE

BILLING
 ├── PAYMENTS
 └── DATABASE
```

Permite responder:

- Quais módulos são afetados por uma alteração?
- Existem dependências circulares?
- Um módulo está acessando diretamente uma camada indevida?
- Quais partes do sistema são independentes?

## **7.3. Dead Code Detector**

Identifica funções, classes e módulos aparentemente não utilizados.

Em vez de carregar código que não participa do fluxo relevante, o Harness pode identificá-lo como baixa prioridade.

Atenção: referências dinâmicas, plugins, decorators e chamadas por reflexão podem fazer código parecer não utilizado mesmo quando é necessário.

## **7.4. Similar Code Detector**

Encontra código parecido ou duplicado.

Exemplo:

```
validate_user()
validate_admin()
validate_customer()
```

O Harness identifica que as três funções possuem estruturas semelhantes.

Isso ajuda o modelo a não criar uma quarta implementação duplicada.

## **7.5. Convention Detector**

Aprende os padrões do repositório:

```
API:
- FastAPI
- Pydantic
- Dependency Injection

DATABASE:
- SQLAlchemy
- Repository Pattern

TESTS:
- Pytest
- Fixtures compartilhadas
```

O Harness entrega apenas as convenções relevantes para a tarefa.

## **7.6. Change-Aware Indexing**

Quando um arquivo muda, o Harness atualiza somente o que foi afetado.

Exemplo:

```
Alterado:
users/service.py

Reindexar:
- create_user()
- update_user()

Invalidar resumos:
- create_user()
- update_user()
- dependências afetadas
```

Não há necessidade de reconstruir o índice do projeto inteiro.

# **8. Otimização de modelos e custo**

Este último grupo atua na escolha de qual inteligência utilizar em cada tarefa.

| Funcionalidade       | O que faz                                     | Caso de uso               |
| -------------------- | --------------------------------------------- | ------------------------- |
| Model Router         | Escolhe modelo conforme complexidade          | Busca vs. arquitetura     |
| Cheap Model First    | Usa modelo barato inicialmente                | Classificação e extração  |
| Escalation           | Recorre a modelo mais forte quando necessário | Problemas difíceis        |
| Local Analysis First | Tenta resolver questões deterministicamente   | Imports e sintaxe         |
| Cached Summaries     | Reutiliza resumos anteriores                  | Documentação de código    |
| Token Estimator      | Estima custo antes de enviar                  | Evitar contexto excessivo |
| Cost Budget          | Limita gastos por tarefa                      | Controle de SaaS          |
| Batch Processing     | Agrupa tarefas sem urgência                   | Indexação e documentação  |

Um exemplo de distribuição:

| Tarefa                     | Executor preferencial |
| -------------------------- | --------------------- |
| Encontrar função           | Índice local          |
| Verificar sintaxe          | Parser local          |
| Resolver imports           | Analisador local      |
| Encontrar referências      | Índice local/LSP      |
| Selecionar testes          | Harness               |
| Resumir arquivo            | Modelo barato         |
| Projetar arquitetura       | Modelo forte          |
| Implementar funcionalidade | Modelo principal      |
| Investigar bug complexo    | Modelo forte          |

A regra é simples: **não pagar tokens de inteligência para executar tarefas que um algoritmo determinístico resolve.**

# **9. Quais tecnologias usar para construir isso?**

Como você está usando Python no Windows, eu seguiria esta combinação:

[File:Python logo 01.svg - Wikimedia Commons](https://images.openai.com/static-rsc-4/4WQnbUUJdvO4G_O54H-9RXYeiNC8ap-hadl7zQO_37z43QV44clQv_3mffdRKUsamUYFp5veqRIRVDSmAnDHlkj1JtcAh46t9rVGeEsTz7Kfg4qMWcGYIrrsCkO7nIRnHcOOcRu-Lm-tFOE47ydEtspq6XPPqxxyX0kFOlIlqkM?purpose=inline)

**Python AST**

Começar por aqui

Parser nativo para analisar funções, classes, imports, decorators e estruturas aninhadas de Python.

[Documentação](https://docs.python.org/3/library/ast.html?utm_source=chatgpt.com)

**Tree-sitter**

Próxima etapa

Parser incremental e multilíngue. Excelente para Python, TypeScript, JavaScript, Rust e outras linguagens.

[Documentação](https://tree-sitter.github.io/tree-sitter/?utm_source=chatgpt.com)

[100 Best Claude Plugins - Most Installed Updated Weekly](https://images.openai.com/static-rsc-4/v3mol5yytJtskJnheiKcm8qs1It6OVR0CCpaRGxgaO-ofCX8l7qvsR9mGsjSXZFXnMwfaVKS38JfLXlzrVUrDRwBtPCYlDUA9qvhpqMyruHGAIT9dK6ANnYApwzhA7DbufgbQIiSNfC5jv6Rqm2h4HIYIgbyErHUn9-Uqr3L2Q8?purpose=inline)

**Pyright**

Resolve tipos e referências sem depender apenas de análise textual.

[GitHub](https://github.com/microsoft/pyright?utm_source=chatgpt.com)

[Language Server Protocol (LSP): How Editors Speak Code · Open Science Labs](https://images.openai.com/static-rsc-4/RUvX9fZ5iivwWIDDUhNzIejPY4Om1EsM35brNKxCgxXnpkqCmPeNwcqglAeT7jnOt6AK3ZmO-zE2BtsITlwZbeP-6kbwuQvWG6A_OAKaShIBOGDL1d2xb4oO8iE39t5gCR1EZB54yIHmXvFsKqlEyz9MJD2nF7Qi4kNWWa74Rfg?purpose=inline)

**Language Server Protocol**

Permite consultar definições, referências, hierarquia de chamadas e símbolos através de servidores de linguagem.

[Documentação](https://microsoft.github.io/language-server-protocol/?utm_source=chatgpt.com)

[Free Download SQLite Logo in Vector Formats](https://images.openai.com/static-rsc-4/4xTVn01t1WPxD08-pKJLia1IP4Eg27txL8vqYML4j7hKw2D3oT7c_-pyHXrtJPFliXkMD5H44EGTY8hwILOMR7btgsWrcwdGnmNQUuhlfNLAs4_ujaKWtnUJKdymevunuvjz7kto60B5tNh8kr9s34pMZsPEAlwZ43A_ChinDr4?purpose=inline)

**SQLite**

Armazena índice de símbolos, relações, hashes, resumos e histórico de alterações.

[Site oficial](https://sqlite.org/?utm_source=chatgpt.com)

Eu não colocaria tudo desde o começo.

O Python AST consegue entregar muito valor sem dependências adicionais. Tree-sitter entra quando você quiser suportar vários idiomas. LSP entra quando precisar de resolução semântica mais precisa.

# **10. Minha priorização para construir o Harness**

Agora vamos transformar todas essas possibilidades em uma ordem de implementação.

**Seleção de funcionalidades**

Marque as funcionalidades que devem entrar na arquitetura inicial. Prioridade 5 significa maior impacto esperado.

20 selecionadas

Selecionar todas

Índice e leitura8/8

**Project Index**

Impacto 5/5

Mapear arquivos, módulos, funções, classes e imports.

**Symbol Reader**

Impacto 5/5

Localizar e ler funções pelo nome.

**Nested Function Resolver**

Impacto 5/5

Expandir funções internas e closures relevantes.

**Dependency Expansion**

Impacto 5/5

Resolver funções chamadas automaticamente com profundidade limitada.

**Import Resolver**

Impacto 5/5

Encontrar as definições dos imports locais.

**Call Graph**

Impacto 5/5

Mapear quem chama quem.

**Reference Finder**

Impacto 4/5

Encontrar todos os usos de um símbolo.

**Type Resolver**

Impacto 4/5

Buscar tipos, interfaces e estruturas utilizadas.

Contexto4/6

Edição e validação4/6

Eficiência operacional4/6

Usar seleção para definir a arquitetura

## **11. O que eu construiria primeiro, de verdade**

Eu não começaria pelo agente mais inteligente. Começaria pelo mecanismo que torna qualquer modelo mais inteligente quando trabalha com código.

Minha primeira versão teria apenas dez ferramentas centrais:

| Ferramenta            | Responsabilidade                         |
| --------------------- | ---------------------------------------- |
| `project_index`       | Indexar a estrutura do projeto           |
| `search_symbols`      | Procurar funções, métodos e classes      |
| `read_symbol`         | Ler uma definição específica             |
| `expand_dependencies` | Ler dependências recursivamente          |
| `find_references`     | Encontrar quem utiliza um símbolo        |
| `read_context`        | Montar contexto dentro de um orçamento   |
| `apply_patch`         | Alterar blocos específicos               |
| `analyze_impact`      | Identificar possíveis efeitos colaterais |
| `run_related_tests`   | Executar testes relevantes               |
| `get_task_state`      | Recuperar o estado compacto do trabalho  |

O detalhe mais importante é que essas dez ferramentas não devem ser dez operações isoladas. Elas precisam compartilhar o mesmo índice local.

**Minha aposta técnica principal é o&#x20;**`Code Context Engine`**: um mecanismo determinístico que transforma qualquer solicitação do agente em um pacote de código relevante, com dependências resolvidas, deduplicadas e limitadas por orçamento de tokens.**

É aí que está a maior oportunidade de economia. Em vez de tentar fazer o DeepSeek ler melhor 500 mil tokens, fazemos o Harness descobrir que talvez ele só precise receber 8 mil.