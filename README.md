# SKYNET

Harness de agente de programação para terminal (Windows / PowerShell).

O projeto tem três formas de uso, todas sobre o mesmo núcleo:

| Modo | Entrypoint | O que é |
|---|---|---|
| Agente único | `harness/agent.py` | um agente no terminal, com confirmação de comandos |
| Serviço + chat | `harness/service.py` + `harness/client.py` | serviço HTTP em background que sobrevive a **hot reload** do worker; o chat é só um cliente |
| Equipe | `harness/team.py` ou `TEAM` no plugin | vários agentes que conversam entre si por um **canal** (todos ou subconjunto) |

> `mini_code.py` (na raiz) e `harness/mini_code.py` são a versão original de arquivo único. Ficam apenas como referência — não são usados pelo harness novo.

---

## Índice

1. [Requisitos](#requisitos)
2. [Configuração (.env)](#configuração-env)
3. [Estrutura do projeto](#estrutura-do-projeto)
4. [Início rápido](#início-rápido)
5. [Modo 1 — agente único no terminal](#modo-1--agente-único-no-terminal)
6. [Modo 2 — serviço em background + chat (hot reload)](#modo-2--serviço-em-background--chat-hot-reload)
7. [Modo 3 — multi-agente + canal](#modo-3--multi-agente--canal)
8. [Ferramentas do agente](#ferramentas-do-agente)
9. [Índice de símbolos (ler código sem gastar LLM)](#índice-de-símbolos-ler-código-sem-gastar-llm)
10. [Custo de contexto (tokens)](#custo-de-contexto-tokens)
11. [Como funciona o hot reload](#como-funciona-o-hot-reload)
12. [API HTTP do serviço](#api-http-do-serviço)
13. [Segurança e autorização de comandos](#segurança-e-autorização-de-comandos)
14. [Testes](#testes)
15. [Logs e diagnóstico](#logs-e-diagnóstico)
16. [Problemas comuns](#problemas-comuns)
17. [Limitações conhecidas](#limitações-conhecidas)
18. [Referência rápida](#referência-rápida)

---

## Requisitos

- Python 3.13 (validado com 3.13.14)
- `powershell.exe` disponível (a ferramenta `run_command` usa `-NoLogo -NoProfile -NonInteractive -Command`)
- `git` instalado — opcional, mas é o que permite `git status`, `git commit` etc. pelo agente (validado com git 2.53.0.windows.3)

Instalação das dependências:

```powershell
pip install -r requirements.txt
```

(versões validadas, presas em `requirements.txt`: fastapi 0.136.3, pydantic 2.13.4,
uvicorn 0.48.0, openai 3.72.0, python-dotenv 1.2.2, pytest 9.0.3, httpx 0.28.1)

Onde cada uma é usada:

| Pacote | Para quê |
|---|---|
| `openai` | cliente do OpenRouter (API compatível com OpenAI) |
| `python-dotenv` | leitura do `.env` (`dotenv_values`) |
| `fastapi` + `pydantic` | API HTTP do serviço |
| `uvicorn` | servidor que roda a API |
| `pytest` | testes |
| `httpx` | exigido pelo `TestClient` do FastAPI nos testes |

---

## Configuração (.env)

O arquivo padrão é `harness/.env`. Precedência: **variáveis de ambiente > arquivo `.env` > padrões internos**.

```env
OPENROUTER_API_KEY=sk-or-v1-...
MODEL=deepseek/deepseek-v4.1-flash-1214
```

| Variável | Padrão | Função |
|---|---|---|
| `OPENROUTER_API_KEY` | — (**obrigatória**, exceto com `--llm fake`) | credencial do OpenRouter |
| `MODEL` | `deepseek/deepseek-v4.1-flash-1214` | modelo enviado ao OpenRouter |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | endpoint do provedor |
| `HARNESS_TIMEOUT` | `120.0` | timeout HTTP da chamada ao modelo (s) |
| `HARNESS_MAX_RETRIES` | `2` | tentativas HTTP do cliente OpenAI |
| `HARNESS_MAX_TURNS` | *(vazio = **sem limite**)* | máximo de iterações por mensagem; `0`/`ilimitado`/`sem limite`/vazio = sem limite |
| `HARNESS_MAX_TURN_TOKENS` | *(vazio = sem limite)* | orçamento acumulado opcional de tokens por turno; `0`/vazio = sem limite |
| `HARNESS_MAX_MODEL_CALLS` | *(vazio = sem limite)* | teto opcional de chamadas ao modelo por turno; `0`/vazio = sem limite |
| `HARNESS_MAX_TOKENS` | `8000` | `max_tokens` da resposta |
| `HARNESS_MAX_READ_BYTES` | `500000` | limite de leitura de arquivo |
| `HARNESS_MAX_WRITE_BYTES` | `500000` | limite de escrita/edição de arquivo |
| `HARNESS_COMMAND_TIMEOUT` | `120` | timeout de cada comando PowerShell (s) |
| `HARNESS_TURN_TIMEOUT` | `86400` | tempo máximo de um turno no serviço (s) — estourou, vira `504` **sem repetir** o job |
| `HARNESS_HISTORY_LIMIT` | `40` | quantas mensagens do chat o modelo recebe — vale para o agente único e para a memória de cada agente da equipe; o payload serviço→worker já vai cortado (alinhado para começar em `user`) e o histórico completo continua em `/history` |
| `HARNESS_MAX_TOOL_CHARS` | `16000` | teto do que **entra no contexto** por resultado de ferramenta (`read_file` pode trazer 500 KB); o resto vira `… (truncado: N caracteres omitidos)` |
| `HARNESS_TOOL_KEEP_FULL` | `4` | quantos resultados de ferramenta ficam **inteiros** no contexto do turno; os mais antigos viram `[resultado antigo de read_file omitido — N caracteres; chame read_file de novo se precisar]` |
| `HARNESS_CONTEXT_BUDGET` | `600000` | teto de **caracteres** do contexto de um turno (fora o prompt de sistema). Passando disso, o contexto é compactado até caber. `0` = sem teto. Tem de comportar a retenção por arquivo (60% do teto, até 240.000 chars por arquivo em estudo) |
| `HARNESS_AUTO_APPROVE` | `false` | libera **comandos comuns** por padrão (equivalente a deixar `--auto` sempre ligado). Os comandos perigosos **continuam** pedindo confirmação/bloqueados. O cliente lê esse padrão em `/status`; `--auto` liga e `/auto off` no chat desliga |

> Existe um `.env.example` na raiz com todas as variáveis comentadas.

`.gitignore` (raiz) ignora `.env`, `.mini-harness/` e os `__pycache__/` do projeto.

---

## Estrutura do projeto

```text
SKYNET/
+-- pyproject.toml, requirements.txt, README.md
+-- tools/
|   +-- refactor_python.py      AST inventory, line budget, deterministic extraction
|   +-- split_pytests.py        split tests without rewriting test bodies
+-- mini_code.py                historical single-file reference
+-- harness/
    +-- agent.py, service.py, client.py, team.py  compatible entrypoints
    +-- plugins/agent_plugin.py  replaceable behavior
    +-- mini_harness/
    |   +-- agent/              context, reads, cache, and turn loop
    |   +-- codeindex/          model, persistence, resolution, public facade
    |   +-- service/            protocol, API, supervisor, pool, watcher, worker
    |   +-- client.py           public client facade
    |   +-- client_api.py, client_progress.py, client_repl.py
    |   +-- tools.py, tool_specs.py
    |   +-- retrieval.py, symbols.py, symbolcontext.py, projectmap.py
    |   +-- workspace.py, shell.py, config.py, llm.py, team.py, bus.py
    |   +-- chatinput.py, history.py, toolview.py
    +-- tests/
        +-- test_mini_harness_*.py, test_service_*.py
        +-- test_retrieval_*.py, test_symbols_*.py, test_team_*.py
        +-- smaller suites for loops, CLI, packaging, and tool views
```

### Limite de tamanho e movimentacao sem LLM

Todo arquivo Python mantido no repositorio fica limitado a **600 linhas**. O teste de empacotamento aplica essa regra a arvore do projeto; diretorios de cache e saida de execucao sao ignorados.

O codemod usa AST para localizar declaracoes e decorators, mostra faixas de linhas para revisao, valida um hash da origem antes de aplicar e so grava depois de analisar sintaticamente todas as saidas. Ele move os corpos existentes, preserva a indentacao do escopo e atualiza imports/bases conforme o plano. Para destinos existentes, `destination_line` e `destination_indent` controlam a insercao, protegida pelo hash do arquivo. Para mover metodos, o plano declara `destination_class`, `source_class` e `add_base`. Para dividir testes, `split_pytests.py` move funcoes `test_*` completas e deixa fixtures/helpers no modulo de suporte. Os comandos sao:

```powershell
python tools/refactor_python.py inventory harness
python tools/refactor_python.py check . --limit 600
python tools/split_pytests.py plan harness/tests/test_service.py
python tools/split_pytests.py apply harness/tests/test_service.py --limit 600
```

## Início rápido

```powershell
cd C:\Users\Vaio\Downloads\SKYNET\harness

# Terminal 1 — serviço em background
python service.py

# Terminal 2 — chat
python client.py
```

Sem chave de API (ou sem gastar créditos), use o worker simulado:

```powershell
python service.py --llm fake
```

```powershell
# equipe no terminal, sem serviço
python team.py "liste os arquivos do workspace" --agents dev,revisor
```

---

## Modo 1 — agente único no terminal

```powershell
cd C:\Users\Vaio\Downloads\SKYNET\harness
python agent.py                                  # confirma cada comando
python agent.py --auto                           # libera comandos comuns
python agent.py --workspace .. --model <modelo> --max-turns 20
python agent.py --auto --max-turns 0             # remove só o teto explícito; orçamento segue ativo
```

- Workspace padrão: **diretório atual** (`Path.cwd()`).
- Não há teto automático de iterações, tokens ou chamadas. `--max-turns`, `HARNESS_MAX_TURNS`, `HARNESS_MAX_TURN_TOKENS` e `HARNESS_MAX_MODEL_CALLS` só limitam quando configurados explicitamente. O freio de estagnação encerra ciclos sem informação ou ação nova, e a maratona de leitura (`READ_MARATHON_LIMIT`, 16 voltas seguidas só lendo) encerra turnos que não produzem mudança.
- **Entrada igual à do chat cliente** (`chatinput.py`): paste multi-linha vira uma mensagem só, bloco com `"""`/`'''`/```` ``` ````, continuação com `\`, comandos só em linha única, Ctrl+C cancela a linha sem fechar o agente.
- Log: `<workspace>/.mini-harness/logs/agent.log` (rotativo, 5 MB × 3 backups).
- Comandos locais no prompt:

| Comando | Efeito |
|---|---|
| `/exit` (ou `/quit`, `sair`, `exit`) | encerra |
| `/clear` | limpa o histórico (mantém o prompt de sistema) |
| `/logs` | mostra o caminho do log |
| `/help` | ajuda |

Fluxo de uma mensagem: o agente chama o modelo → se vierem `tool_calls`, executa cada ferramenta e devolve o resultado → repete até o modelo responder só texto (ou `max_turns`). Erros de ferramenta não derrubam o loop: voltam como texto para o modelo se recuperar.

---

## Modo 2 — serviço em background + chat (hot reload)

```
cliente (client.py)  --HTTP-->  SERVIÇO (service.py, nunca reinicia)
                                   ├─ sessões + histórico (memória do serviço)
                                   ├─ vigia de arquivos (debounce)
                                   └─ worker (subprocesso, descartável)
                                        └─ mini_harness + plugins/
```

### Subir o serviço

```powershell
cd C:\Users\Vaio\Downloads\SKYNET\harness
python service.py                            # 127.0.0.1:8765, vigia ligado
python service.py --port 9000 --host 0.0.0.0
python service.py --llm fake                 # worker simulado, sem rede/API key
python service.py --no-watch                 # sem hot reload automático
python service.py --workers 2                # 2 workers: sessões diferentes em paralelo
python service.py --plugin .caminho\plugin.py --workspace .. --debounce 1.5 --interval 0.25 --log-level info
python service.py --version                  # mini-harness 0.4.0
```

| Opção | Padrão | Função |
|---|---|---|
| `--host` / `--port` | `127.0.0.1` / `8765` | endereço do HTTP |
| `--workspace` | pasta pai do `harness` | workspace dos agentes |
| `--plugin` | `plugins/agent_plugin.py` | comportamento carregado pelo worker |
| `--llm` | `openrouter` | `fake` = `FakeLLM` (sem rede, sem chave) |
| `--debounce` | `0.75` | segundos de estabilidade antes de recarregar |
| `--interval` | `0.25` | intervalo entre varreduras do vigia |
| `--no-watch` | — | desliga o hot reload automático |
| `--workers` | `1` | workers em paralelo; `1` = turnos serializados (padrão), `N` = até N turnos simultâneos |
| `--max-turns` | do `.env` | teto explícito de iterações (`0` remove esse teto; orçamento de tokens/chamadas segue ativo) |
| `--turn-timeout` | `HARNESS_TURN_TIMEOUT` / `86400` | segundos máximos por turno |
| `--sessions-dir` | `<workspace>/.mini-harness/sessions` | onde persistir as sessões em JSON |
| `--log-level` | `warning` | log do uvicorn |

O serviço grava log em `<workspace>/.mini-harness/logs/agent.log` (rotativo, 5 MB × 3): início, reloads, falhas, cancelamentos, comandos/ferramentas executados e `usage` por turno. As **sessões** (chat + canal + memória dos agentes) são persistidas em `<workspace>/.mini-harness/sessions/<id>.json` a cada turno — reiniciar o `service.py` não perde mais conversa.

### Conversar (chat cliente)

```powershell
python client.py                       # http://127.0.0.1:8765
python client.py --url http://127.0.0.1:9000 --auto --wait 300
```

| Opção | Padrão | Função |
|---|---|---|
| `--url` | `http://127.0.0.1:8765` | endereço do serviço |
| `--auto` | padrão do serviço (`HARNESS_AUTO_APPROVE`) | deixa o serviço executar comandos comuns |
| `--danger` | desligado | com `--auto`, libera também comandos perigosos (cuidado) |
| `--model` | do serviço | modelo para os turnos desta sessão |
| `--wait` | `120` | segundos que o cliente espera o serviço voltar (retry) |
| `--timeout` | `0` (sem prazo) | segundos máximos de espera por um turno; `0` = espera até o modelo terminar (Ctrl+C cancela no serviço). Com prazo e estouro, o cliente procura a resposta no histórico antes de desistir |
| `--version` | — | imprime a versão (`mini-harness 0.4.0`) e sai |

O banner do cliente mostra `Serviço`, `Sessão` e `Workspace: <caminho> (git: <branch>, limpo | N alteração(ões) não commitada(s))` — o resumo do git é lido no workspace informado pelo serviço (`/status`) com `git rev-parse`/`git status`; se não for repositório (ou git ausente) a linha aparece sem o `(git: …)`. Funciona também em repositório sem commits (`symbolic-ref`).

A linha `Modo:` diz se os comandos comuns estão liberados. Sem `--auto`, o cliente **herda o padrão do serviço** (`HARNESS_AUTO_APPROVE`, lido em `/status`) e mostra `Modo: AUTO (padrão do serviço: HARNESS_AUTO_APPROVE)`; quando bloqueado, mostra `Modo: CONFIRMAÇÃO (comandos bloqueados)`. O `/auto on|off` do prompt sempre manda e vale só para aquele chat.

Enquanto um turno roda, o chat mostra **o que o agente está fazendo** (o cliente consulta `/status` a cada 2,5 s): cada passo novo do worker sai como uma linha — `· pensando (iteração 2)`, `· lendo harness/mini_harness/shell.py`, `· leu shell.py (0.1s)`, `· escreveu nota.txt (0.0s)`, `· executou comando Write-Output 'ola' (0.5s)`. Quando não há passo novo (ex.: o modelo está demorando), aparece a **atividade atual, não um cronômetro solto** — `· pensando (iteração 4) — 30s` — e só depois de 10 s sem nada novo, para não inundar o chat. **Ctrl+C cancela o turno no serviço** (`POST /sessions/{id}/cancel`) em vez de fechar o chat. Ao fim, se o provedor informar, aparece `· uso: X tokens (prompt A, cache B / completion C)` — `cache` é `cached_tokens` (quando o provedor informa), o que mostra se o cache de prompt está batendo.

### Entrada multi-linha e paste

`input()` lê uma linha por vez: num console, um paste de várias linhas deixa o resto no buffer — e o chat tratava cada linha colada como mensagem separada. O leitor de entrada (`mini_harness/chatinput.py`, usado pelo `client.py` **e** pelo `agent.py`) resolve isso:

| Situação | O que acontece |
|---|---|
| **Paste de várias linhas no console** | as linhas já bufferizadas são drenadas e unidas numa **única mensagem** (as seguintes entram sem prompt repetido; o texto já está ecoado na tela) |
| **Bloco controlado** | linha que é só `"""`, `'''` ou ```` ``` ```` abre um bloco que fecha na **mesma** cerca; as cercas não entram no texto |
| **Continuação** | linha terminada em `\` continua na próxima (a barra sai; o resto da linha é preservado) |
| **Mensagem multi-linha** | antes de enviar aparece `· mensagem com N linhas (M caracteres)` |
| **Comandos `/...`** | só valem quando a mensagem tem **uma linha só** — colar um texto que começa com `/exit` manda o texto para o modelo, não sai do chat |
| **Ctrl+C** | com a linha vazia cancela a digitação e **continua o chat** (`Ctrl+C cancela a linha; use /exit ou Ctrl+Z para sair`); durante um turno, cancela o turno |
| **EOF (Ctrl+Z / fim do pipe)** | encerra o chat como antes |
| **stdin redirecionado/pipe** | volta ao comportamento linha a linha (automação: `printf 'a\nb\n/exit\n' \| python client.py` manda duas mensagens) |

A detecção de paste é por console de verdade (`msvcrt.kbhit()` no Windows, `select` em TTY no POSIX); se o console não permitir detectar, as cercas e a continuação por `\` funcionam sempre.

Comandos locais no prompt do cliente:

| Comando | Efeito |
|---|---|
| `/exit` | encerra |
| `/status` | estado do serviço, do worker e do turno em andamento (`job.elapsed`) |
| `/reload [wait]` | hot reload do worker agora; `wait` = segundos que espera um turno acabar |
| `/new` | nova sessão (a anterior fica guardada com o histórico/canal dela) |
| `/auto [on\|off]` | libera comandos comuns neste chat |
| `/danger [on\|off]` | com `/auto`, libera também comandos perigosos |
| `/model [nome]` | troca o modelo dos próximos turnos (`off` volta ao do serviço) |
| `/cancel` | cancela o turno em andamento desta sessão (`POST /sessions/{id}/cancel`); Ctrl+C durante a espera faz o mesmo |
| `/history` | histórico da sessão (chat) |
| `/channel` | transcript do canal da equipe (mensagens entre agentes) |
| `/clear` | limpa chat, canal e memória dos agentes |
| `/help` | ajuda |

A sessão é criada pelo cliente ao abrir (`POST /sessions`) e vive **no serviço** — não no worker. Por isso trocar o worker durante um reload não perde conversa.

### Como o worker é tratado

- **Sem estado**: o worker não guarda nada. O serviço envia junto de cada job o histórico do chat, o **estado do canal** (`channel_state`) e a **memória de cada agente** (`histories`), e salva de volta o que o worker devolve. É isso que faz a conversa continuar entre mensagens do chat e sobreviver ao hot reload.
- **Descartável**: um worker novo é iniciado, precisa responder `ready` + `ping`, e só então substitui o antigo.
- **Política de repetição**: só **morte inesperada** do worker (processo caiu no meio do turno) sobe outro e repete o job **uma** vez — e o contador `retries` em `/status` registra isso; se o worker morrer de novo, o erro sobe (não há laço). **Timeout não repete** (as ferramentas já podem ter agido): o worker travado é **morto direto** (`terminate`, sem esperar desligamento educado) e o turno vira `504` em ~`turn_timeout` s. Cancelamento nunca repete (`409`). O cliente repete apenas em `503/425/429` e em conexão recusada, avisando `[cliente] serviço ocupado/reiniciando... aguardando...`.
- **Um turno por vez (padrão)**: com `--workers 1` (padrão) os turnos são serializados por um lock de job; `status()`/`reload()` usam outro lock (`_state_lock`), curto — por isso `/health`, `/status` e `/cancel` respondem mesmo com turno longo em andamento, e o vigia espera o turno terminar antes de trocar de worker (não perde o reload).
- **Concorrência com `--workers N` > 1 (`WorkerPool`)**: o serviço sobe N workers independentes (processo próprio cada). Cada turno pega o primeiro slot livre; se todos estiverem ocupados, espera — a concorrência é limitada por `N`. Como o worker é sem estado, qualquer slot atende qualquer sessão (duas sessões diferentes rodam turnos ao mesmo tempo). `/reload` recarrega todos os slots; `/cancel` cancela só o slot cuja sessão bate com o `session_id`; `/status` mostra `max_workers` e `workers: [{slot, pid, alive, plugin, model, job}]`. Custo: N processos (memória) e o spawn inicial de cada um.

---

## Modo 3 — multi-agente + canal

Dois caminhos, o mesmo núcleo (`bus.py` + `team.py`):

### a) Pelo plugin (dentro do serviço ou do agente)

Edite `harness/plugins/agent_plugin.py`:

```python
TEAM = (
    ("dev", "desenvolvedor", "Implemente e rode os testes."),
    ("revisor", "revisor de código", "Revise e aponte problemas pelo canal."),
)
MAX_ROUNDS = None   # None/0 = sem limite (padrão)
```

- `TEAM = None` → um único agente atende (padrão).
- `MAX_ROUNDS` — teto de rodadas; ausente, `None` ou `0` = **sem limite**: a equipe conversa até ninguém ter pendência.
- `TEAM` aceita tuplas `(nome, papel[, instruções])`, `dict` ou `AgentSpec`.
- Opcional: `def build_team_llm(config, spec): ...` para dar um LLM por agente; sem isso todos usam o mesmo cliente.
- Salvou o arquivo → o serviço (com o vigia ligado) sobe um worker novo e as próximas mensagens já usam a equipe.

### b) Direto no terminal

```powershell
cd C:\Users\Vaio\Downloads\SKYNET\harness
python team.py "revise a pasta plugins" --agents dev,qa,revisor --auto
python team.py "tarefa maior" --agents dev,qa --max-rounds 4     # com teto de rodadas
```

`--agents` usa o catálogo padrão (`dev`, `revisor`); nomes novos viram `agente <nome>`. `--max-rounds 0` (padrão) = **sem limite de rodadas**; um inteiro positivo impõe teto. `HARNESS_MAX_TURNS`, `HARNESS_MAX_TURN_TOKENS` e `HARNESS_MAX_MODEL_CALLS` definem limites opcionais por agente/turno.

### Como a conversa funciona

1. **Rodada 1** — todos os agentes recebem a tarefa. Quem rodou antes e já mandou mensagem é entregue ao colega seguinte **no mesmo turno** (a mensagem entra no *prompt*).
2. **Rodadas seguintes** — só entra em cena quem tem mensagem não lida.
3. Termina quando ninguém tem pendência (`parada=completed`). Só aparece `parada=max_rounds` se um teto for definido (plugin `MAX_ROUNDS` ou `--max-rounds`), e mesmo assim **não** é tratado como erro de turno.
4. **Canal e memória são persistentes**: o estado do canal (mensagens + cursores por participante) e a memória de cada agente (últimas 40 mensagens `user`/`assistant`) vivem no **serviço**, como as sessões. Na próxima mensagem do chat a equipe continua de onde parou — inclusive pendências que sobraram de um turno interrompido — e nada disso se perde num hot reload do worker.

Ferramentas do canal (habilitadas só para quem está em equipe):

```
send_message(to=["qa"], content="terminei, pode testar?")     # um só
send_message(to=["qa","revisor"], content="dois de uma vez")  # subconjunto
send_message(to=["*"], content="avisem a todos")               # todos, menos o remetente
read_messages()                                                # não lidas para mim
```

Semântica do `Channel`:

- `"*"` é resolvido **no envio**: vira a lista explícita dos outros participantes (o remetente não recebe a própria mensagem).
- Cada participante tem cursor de leitura próprio: o que `qa` leu continua disponível para `revisor`.
- Regras que geram erro (voltam como texto para o modelo): participante desconhecido, mensagem vazia, lista de destinatários vazia, remetente não registrado, ninguém além do remetente no canal.
- No serviço, o resultado do turno inclui eventos `{"type": "channel", ...}` (somente as mensagens **novas** daquele turno) e `{"type": "tool", "agent": ...}`. O transcript completo fica em `GET /sessions/{id}/channel` e no comando `/channel` do cliente. O cliente imprime:

```
  ↳ canal: dev -> revisor: dev: mensagem 1
  · ferramenta revisor · send_message: Mensagem #4 enviada para: dev
```

---

## Ferramentas do agente

| Ferramenta | Argumentos | Observações |
|---|---|---|
| `list_files` | `path`, `recursive`, `pattern` | ignora `.git`, `__pycache__`, `node_modules`, `.venv`, `venv`, `.mini-harness`; `recursive=True` desce em subpastas (`FILE caminho/relativo`) e `pattern` filtra por nome (`*.py`) — evita `Get-ChildItem -Recurse` |
| `create_directory` | `path` | cria aninhados; recusa se o destino existir e não for diretório |
| `read_file` | `path`, `offset`, `limit` | UTF-8; limite `max_read_bytes`; com `offset`/`limit` devolve a faixa com linhas numeradas (`[arq: linhas 10-14 de 30]`) e o `offset` seguinte — é o que substitui `Get-Content -TotalCount N`. **Antecipação**: faixa grande (`limit` >= 40) é ampliada até a maior faixa contígua que cabe no orçamento (o modelo não gasta uma volta pedindo "o resto"); se o arquivo continuar cortado, vem o mapa dos símbolos que faltam e o harness lê o arquivo inteiro para o prompt de sistema |
| `search_text` | `pattern`, `path`, `max_results`, `ignore_case`, `context` | texto/regex em arquivo ou pasta, devolve `caminho:linha: texto` (até 60 ocorrências **ou** o teto de caracteres da resposta, com aviso) — substitui `Select-String`/`findstr`, uma chamada em vez de uma por arquivo. **Antecipação**: após as ocorrências vem o bloco `CÓDIGO RELACIONADO (AST, sem LLM)` com o código dos 2 símbolos que as contêm, então não é preciso pedir `read_symbol` do que apareceu |
| `read_files` | `paths`, `limit` | lê vários arquivos numa chamada (`=== caminho ===` por arquivo; `limit` = linhas por arquivo, padrão 120); a resposta tem **orçamento total de caracteres** — o que não couber vem como "N arquivo(s) não lidos" em vez de texto picotado |
| `project_map` | `path`, `max_chars` | mapa do projeto montado do índice: pastas, arquivos com os **símbolos de topo**, **imports locais** (quem importa quem), **entradas** (`if __name__ == "__main__"`) e **testes** (resumidos, não um por linha). Use na 1ª volta em vez de listar pastas |
| `search_symbols` | `pattern`, `kind`, `max_results` | procura funções/métodos/classes no **índice AST** do projeto (sem abrir arquivo) e devolve `arquivo:linhas  kind  assinatura  — doc` |
| `read_symbol` | `name`, `depth`, `references`, `max_chars` | lê **uma** função/classe pelo nome: o código (com as aninhadas já dentro), as dependências locais resolvidas por import/`self` (sem repetir) e, com `references=True`, quem a chama. Ver "Índice de símbolos" |
| `inspect_code` | `query`, `max_chars` | localiza símbolos, funções aninhadas, trechos por identificador/stack trace e testes relacionados em uma operação composta |
| `write_file` | `path`, `content` | limite `max_write_bytes`; cria pastas |
| `edit_file` | `path`, `old_text`, `new_text` | `old_text` precisa ser **único**; 0 ou 2+ ocorrências = erro |
| `run_command` | `command` | PowerShell no workspace, com autorização prévia; saída acima de 2 KB vai para `.mini-harness/toolout/` e volta resumida (cabeçalho + últimas linhas + caminho do arquivo) |
| `batch` | `calls`: `[{tool, args}, …]` | executa várias ferramentas em ordem numa única chamada (até 12), devolvendo o resultado de cada uma por índice — é o que evita uma volta ao modelo por operação |
| `send_message` | `to`, `content` | só em equipe (canal) |
| `read_messages` | — | só em equipe (canal) |

Qualquer erro previsto (fora do workspace, arquivo ausente, JSON inválido, argumento errado) volta como **texto** no resultado da ferramenta.

---

## Índice de símbolos (ler código sem gastar LLM)

O harness mantém um índice **local** do código Python (parser `ast`, sem dependência nova):

- o que existe: funções, métodos, classes, **funções aninhadas**, decorators, assinatura, docstring, linhas;
- o que cada uma **chama** (com o receptor: `validar()`, `self._add()`, `modulo.funcao()`, `obj.metodo()`) e de onde vem cada **import** (inclusive relativo);
- **quem chama quem** (referências) e qual arquivo/módulo define cada nome.

Ele fica em `<workspace>/.mini-harness/index.json` e é **incremental**: cada arquivo só é reparseado quando muda (`mtime_ns` + tamanho; o conteúdo tem digest blake2b). Reiniciar o serviço não reindexa o projeto.

Antes da primeira chamada ao LLM, o `ContextPlanner` usa o índice e pistas explícitas da tarefa para pré-carregar um pacote local limitado: símbolos mencionados, funções aninhadas e dependências diretas, caminhos/linhas de stack trace, ocorrências lexicais e testes com nomes relacionados. A busca lexical automática tem tetos de 40 arquivos, 4 MB e um alvo de 350 ms, verificado entre arquivos; cada arquivo também respeita `HARNESS_MAX_READ_BYTES`. O índice poda diretórios ignorados e limita cada atualização a 2.000 arquivos e 10.000 diretórios. Métricas do contexto mostram o que foi examinado e quando a travessia atingiu um teto. A busca é determinística e conservadora; não tenta adivinhar intenção sem evidência. O pacote informa arquivos e símbolos de origem e pode ser complementado com `inspect_code`.

**Arquivo citado no pedido (`readplan.py`)**: se o pedido nomeia um `.py` que existe no workspace, o harness **lê o arquivo ele mesmo** antes da primeira chamada ao LLM e anexa o bloco `ARQUIVO(S) CITADO(S) NO PEDIDO` — numerado (mesmo formato do `read_file`, para o modelo citar linha), com o mapa dos símbolos que faltam quando o arquivo não couber no teto de 40 KB do bloco. Isso fecha um buraco medido: o pacote lexical tem teto de 6 KB e é gasto em busca textual, então `tools.py` citado pelo nome entrava com **0 de 481 linhas** e o modelo ia buscar o arquivo em 26 voltas (cada uma reenviando o prompt inteiro). Como o bloco vai para `messages[0]`, a compactação do turno nunca o apaga. Métricas: `file_plan`, `file_plan_files`, `file_plan_ranges`, `file_plan_chars`.

**Garantia do plano por AST (`astplan.py`)**: quando o pedido é de inspeção de código ("como funciona…", "onde fica…", "explique…"), o harness consulta o índice antes da primeira chamada ao LLM e anexa o bloco `PLANO ESTRUTURAL` — os símbolos mais prováveis com o código (funções aninhadas incluídas) e `USADO POR` para os dois primeiros; sem pista lexical nenhuma, uma listagem compacta do índice por arquivo (com as aninhadas) em vez de deixar o modelo descobrir o projeto lendo arquivos inteiros. O plano roda **mesmo quando o pacote lexical já achou símbolo** (antes bastava 1 símbolo para desligar o índice inteiro): o que já está no prompt — símbolo do pacote lexical, arquivo citado e tudo que estiver *dentro* daquelas faixas — é pulado, e se nada novo sobra o plano volta vazio em vez de repetir código. As faixas de linhas que o plano entregou entram na mesma cobertura usada por `read_file`, junto com o total de linhas do arquivo: pedir de novo o que já está no prompt é barrado antes de gastar a volta (métricas `inspection_plan`, `inspection_plan_symbols`, `inspection_plan_ranges` e `inspection_plan_chars`).

O pacote inicial é medido junto com cada turno. No chat e no log do serviço, as métricas mostram chamadas ao LLM, ferramentas pedidas/executadas, linhas solicitadas, linhas novas e sobrepostas, e tamanho do contexto pré-carregado. `metrics` também aparece na resposta HTTP do turno.

Durante o turno, o agente mantém cobertura de linhas por arquivo/versionamento para o contexto inicial e resultados de leitura ainda visíveis. Releitura totalmente coberta é bloqueada com uma mensagem para reutilizar o contexto; leitura parcialmente sobreposta retorna só as linhas novas. Resultados compactados deixam de contar como cobertura visível, e uma edição invalida a cobertura da versão anterior. `Workspace` reutiliza snapshots UTF-8 com cache LRU limitado, compartilhado por leitura em faixa, busca textual e extração de símbolos; gravações do Harness invalidam o snapshot.
**Arquivo grande (o que fazia o modelo reler mil vezes)**: `HARNESS_MAX_TOOL_CHARS` ? 16.000 ? cabe um m?dulo Python de ~400 linhas numa leitura s?. Quando o arquivo n?o cabe, a resposta continua numerada, com `? continua; use offset=N` (o filtro de sobreposi??o preserva esse aviso: antes ele era apagado e o corte chegava cego) e, se o arquivo ? Python, vem com o **mapa do que falta**: os s?mbolos a partir do `offset` indicado, para o modelo chamar `read_symbol(name)` em vez de pedir outra janela. Al?m disso, os resultados de leitura **substanciais** ficam retidos por arquivo mesmo fora da janela de `tool_keep_full` (at? 6 arquivos, 240.000 chars por arquivo, 60% do `HARNESS_CONTEXT_BUDGET`, soltados se o or?amento apertar): pedir de novo uma faixa que j? est? no prompt ? barrado como `LEITURA BLOQUEADA` em vez de custar mais uma volta ao LLM.

**Arquivo em estudo, sob demanda (`agent/inspection.py`)**: a retenção escolhe os arquivos por **cobertura entregue no turno**, n?o por rec?ncia — era o defeito do log real: bastava o modelo abrir 3 outros arquivos (testes, uma c?pia `.mini-harness/_snap_*.py`, um vizinho) para o arquivo estudado perder TODOS os pinos, a compacta??o troc? suas janelas por stub, a cobertura cair e a releitura da mesma faixa ser liberada (24 leituras de `astplan.py` no turno, 14 delas subfaixas de faixas j? pedidas). E, quando o turno j? pediu 2+ faixas do mesmo arquivo cobrindo 25% dele, o harness l? o arquivo INTEIRO uma vez, injeta no bloco `ARQUIVO EM ESTUDO` em `messages[0]` (que a compacta??o n?o apaga) e troca os resultados antigos daquele arquivo por stub — a releitura passa a ser barrada e o modelo para de pedir a mesma janela. M?tricas: `file_materialized`, `file_materialized_chars`.


O fluxo do índice expõe três ferramentas principais:

```
project_map()                      # 1ª volta: onde estou?
  PROJETO: 37 arquivo(s) .py, 841 símbolo(s)
  MÓDULOS
  mini_harness/  (modulos do runtime, organizados por responsabilidade)
    agent/: core.py, context.py, readstate.py, turn.py
    codeindex/: model.py, index.py, storage.py, lookup.py
    ...
  IMPORTS LOCAIS (quem importa quem) — nomes relativos a `mini_harness.`
    agent -> llm, tools
    service.worker -> agent, config, llm, shell, symbolcontext, ...
  ENTRADAS (`python <arquivo>`): agent.py, service.py, client.py, team.py
  TESTES: tests/test_service_*.py, tests/test_symbols_*.py, tests/test_retrieval_*.py, ...

search_symbols(pattern="compact", kind="function")
  - harness/mini_harness/agent/context.py:196-239  method  def _enforce_context(self) -> None  — Mantém o contexto ...

read_symbol(name="_enforce_context", depth=1, references=True)
  SÍMBOLO: Agent._enforce_context  (method)
  ARQUIVO: harness/mini_harness/agent/context.py  linhas 196-239
  ASSINATURA: def _enforce_context(self) -> None
  ANINHADAS (já dentro do código abaixo): ...
  --- harness/mini_harness/agent/context.py:196-239 ---
  <código>
  --- DEPENDÊNCIAS (1 nível) — 3 símbolo(s), sem repetir ---
  [1] Agent._live_tool_results  (...:340-345, EXACT — chamada direta a partir de Agent._enforce_context)
  ...
  USADO POR (2, casamento por nome): Agent.run (...), Agent._context_chars (...)
  ORÇAMENTO: 8000 chars | usados ~1200
```

Regras que evitam contexto inútil (o índice **não inventa** dependência):

| Grau | Quando |
|---|---|
| `EXACT` | função aninhada do próprio símbolo, outro símbolo no mesmo arquivo, `self.metodo`/`cls.metodo`, import resolvido para o módulo/arquivo |
| `LIKELY` | nome **único** no projeto inteiro, sem import que o ligue ali (palpite estrutural, declarado como tal) |
| `UNRESOLVED` | `obj.metodo()` (receptor desconhecido), biblioteca, nome ambíguo — listado no rodapé, **não** carregado |

Detalhes que economizam contexto de verdade:

- as **funções aninhadas não voltam duas vezes**: elas já estão dentro das linhas do pai, então entram só como uma linha no cabeçalho (`ANINHADAS (já dentro do código abaixo): validar (l.17-18)`);
- o **alvo nunca é trocado** por uma dependência: se o orçamento não comportar tudo, as dependências vão para a lista de "omitidos" e o código principal fica (cortado no fim, com a linha exata para continuar lendo com `read_file(offset)`) — piso de 1500 caracteres, teto padrão `HARNESS_MAX_TOOL_CHARS`;
- `references=True` custa uma linha de rodapé (até 8 nomes), não uma busca por arquivo.

Limites conhecidos: só **Python** por enquanto (o resto do projeto continua com `search_text`/`read_file`); chamada em objeto (`obj.metodo()`) e dispatch dinâmico não são resolvidos; não há resolução de tipos ainda.

O `project_map` usa o mesmo índice e divide o orçamento por seção (60% módulos, 25% imports, o resto rodapé), então num projeto grande ele não vira "só a listagem da primeira pasta": o que não coube aparece como `… (mapa cortado: N linha(s) fora do orçamento — use path='subpasta')`. Ele lista **só símbolos de topo** por arquivo (métodos e aninhadas ficam para o `read_symbol`) e resume os testes em uma linha — 400 testes não podem encher o mapa de nomes de `test_*`.

---

## Custo de contexto (tokens)

Cada ida ao modelo reenvia **o prompt de sistema + as especificações das ferramentas + todo o histórico do turno**. Numa volta, isso é o que realmente pesa:

| Parte | Tamanho | Pago em |
|---|---|---|
| Prompt de sistema | ~4,1 KB (~1 020 tokens) | toda iteração |
| Especificações das 13 ferramentas | ~5,5 KB (~1 370 tokens) | toda iteração |
| Contexto local pré-carregado | até 6 KB (~1 500 tokens) | toda iteração do turno |
| Arquivos `.py` citados no pedido | até 40 KB (~10 000 tokens) | toda iteração do turno (evita N leituras em N voltas) |
| Arquivo em estudo (2ª faixa lida do mesmo arquivo) | até 40 KB (~10 000 tokens) | toda iteração do turno (o arquivo entra inteiro e não é compactado) |
| Resultado de ferramenta que entra no contexto | até `HARNESS_MAX_TOOL_CHARS` (8 KB) cada | toda iteração a partir daquela |
| Argumentos de `write_file`/`edit_file`/`batch` | até `HARNESS_MAX_WRITE_BYTES` | toda iteração a partir daquela |
| Histórico do chat (`HARNESS_HISTORY_LIMIT`, 40 mensagens) | variável | toda iteração |

Ou seja: um turno com 20 iterações paga ~44 mil tokens só de cabeçalho, e o custo **cresce a cada iteração** porque o contexto inteiro é reenviado. O harness corta isso em cinco pontos:

1. **Cabeçalho enxuto** — o prompt de sistema (3,4 KB) cita as ferramentas pelo nome e manda a descrição detalhada só nas especificações (que o modelo já recebe em toda chamada); as descrições das ferramentas são curtas. (Eram 8,8 KB de cabeçalho antes desta revisão; a maior parte do ganho veio de enxugar prompt e specs.)
2. **`batch`** — a unidade de trabalho é a volta, não a operação: ler 4 arquivos ou escrever 3 + rodar teste cabe numa única resposta, em vez de 4-5 voltas.
3. **Compactação em blocos** — resultados antigos de ferramenta viram stub de uma linha, mas **de bloco em bloco** (`keep + bloco`, com `bloco = HARNESS_TOOL_KEEP_FULL`): entre dois cortes o prefixo enviado ao modelo é idêntico, então o **cache de prompt** do provedor continua batendo. Cortar a cada volta (janela deslizante) mudava o prefixo em toda chamada: o cache caía a partir do primeiro resultado recompactado.
4. **Argumentos volumosos viram stub** — o conteúdo de um `write_file` (ou a lista de um `batch`) já está no disco; fora da janela, os argumentos viram `{"omitido": "argumentos de write_file omitidos do contexto (N caracteres)"}` (JSON válido). Antes esse texto era reenviado inteiro em cada iteração do turno.
5. **Orçamento do turno** — `HARNESS_CONTEXT_BUDGET` (600000 caracteres) é o freio de emergência: passando disso, a janela encolhe até caber. Ele mede **só o turno atual** (o que vem depois da última mensagem do usuário) — se contasse o histórico do chat, uma conversa longa estouraria o orçamento em toda iteração e a compactação apagaria resultado que o modelo acabou de receber. E a janela nunca desce abaixo de **1** resultado: o mais recente sempre chega inteiro ao modelo.

Ferramentas de leitura também param antes do corte cego: `read_files` tem um **orçamento total** de caracteres (padrão `max_result_chars`, alinhado a `HARNESS_MAX_TOOL_CHARS`) e diz quantos arquivos ficaram de fora em vez de entregar um texto picotado no meio; `search_text` para em `max_results` **ou** no teto de caracteres, com aviso.

O `ContextPlanner` reduz a investigação inicial sem uma rodada do LLM. Para buscas novas, `inspect_code` combina índice, funções aninhadas, dependências, trechos lexicais e testes prováveis numa operação. `project_map`, `search_symbols` e `read_symbol` continuam disponíveis para ampliar ou confirmar a seleção.

**Antecipação (o harness adianta o próximo passo óbvio, sem LLM)**: `read_file` de faixa grande devolve a maior faixa contígua que cabe no orçamento; leitura cortada de um `.py` faz o harness ler o arquivo inteiro para `messages[0]` na mesma volta (`ARQUIVO EM ESTUDO`); `search_text` já anexa o código dos símbolos encontrados; o prompt manda o modelo entregar de uma vez todas as chamadas que já pode fazer (o que depende do resultado fica para a volta seguinte). O ganho é em número de idas ao modelo: uma tarefa que exigia "ler faixa → pedir o resto → buscar o símbolo → ler o símbolo" passa a caber numa volta.

Como saber se está funcionando: a linha de uso do chat mostra o cache.

```
  · uso: 18450 tokens (prompt 16200, cache 14200 (87%) / completion 2250)
```

`cache` é `cached_tokens`; percentual alto (acima de ~70%) significa que o prefixo está estável e você está pagando barato pelo que já foi enviado. Cache zerado em todas as voltas indica prompt mudando (plugin/`EXTRA_PROMPT` alterado, `HARNESS_HISTORY_LIMIT` pequeno demais, ou contexto sendo cortado a cada iteração).

Ajustes úteis quando a conta aperta:

| Situação | Botão |
|---|---|
| turnos muito longos com muita leitura | `HARNESS_TOOL_KEEP_FULL=2` e/ou `HARNESS_MAX_TOOL_CHARS=4000` |
| histórico do chat pesado entre mensagens | `HARNESS_HISTORY_LIMIT=20` (corte em blocos, cache preservado) |
| quer teto duro de iterações | `HARNESS_MAX_TURNS=15` / `--max-turns 15` |
| quer resposta mais curta do modelo | `HARNESS_MAX_TOKENS=2000` |
| quer teto duro de contexto por turno | `HARNESS_CONTEXT_BUDGET=20000` |

---

## Como funciona o hot reload

O **serviço** (HTTP + sessões) nunca reinicia. Quem troca de versão é o **worker**.

1. `Watcher` varre as pastas vigiadas a cada `--interval` segundos (`plugins/` e `mini_harness/`; extensões `.py .json .toml .ini .txt .md .yaml .yml`; pastas `__pycache__`, `.git`, `.mini-harness`, `.pytest_cache` ignoradas).
2. Ele só dispara quando o instantâneo **estabiliza**: o mesmo resultado em duas varreduras seguidas e por pelo menos `--debounce` segundos. Mudanças em cascata reiniciam a janela — o reload não acontece "a cada salvamento".
3. O instantâneo é `(mtime_ns, tamanho, digest blake2b)` — gravações rápidas de mesmo tamanho/mtime não passam despercebidas.
4. `WorkerManager.reload()` sobe um worker novo e exige `ready` + `ping`. Só então troca e fecha o antigo.
5. Se o código novo estiver quebrado (erro de sintaxe, plugin inválido, falta de chave), o worker **antigo continua atendendo** e o erro aparece em `last_error` (`/status`):

```
[service] hot reload OK: worker pid=27896 em 0.55s
[service] hot reload FALHOU (worker antigo mantido): worker encerrou (exit code 1) ... stderr: ERRO: Plugin inválido (plugin.py): SyntaxError: ...
```

Detalhes que já custaram bug e estão cobertos por teste:

- o plugin é lido e compilado **do fonte** (`compile`/`exec`), sem cache de módulo e sem `.pyc` — senão o mesmo arquivo com mtime/tamanho iguais entregaria código velho;
- o worker força UTF-8 em stdin/stdout/stderr (`configure_stdio`), e o supervisor espera o processo sair + drena o stderr antes de montar a mensagem de erro (evita mojibake e `exit code None`);
- reload manual: `/reload` no cliente ou `POST /reload` (retorna `409` quando o reload é recusado, sem derrubar nada).

O que **não** é recarregado: o processo do serviço (código de `server.py`/`manager.py` em execução continua o mesmo até você reiniciar o serviço). Mudanças em `mini_harness/` afetam o worker (novo processo), não o supervisor.

---

## API HTTP do serviço

| Método | Rota | Resposta |
|---|---|---|
| `GET` | `/health` | `{"status": "ok" \| "degraded", "worker": {...}}` |
| `GET` | `/status` | `alive`, `pid`, `worker_started_at`, `service_uptime`, `workspace`, `reloads`, `retries`, `last_reload_at`, `last_error`, `plugin`, `model`, `job` (`{"id", "session", "elapsed", "progress", "steps"}` ou `null`), `max_workers`, `workers` (`[{slot, pid, alive, plugin, model, job}]`), `auto_approve` (padrão de `HARNESS_AUTO_APPROVE` que o cliente usa) |
| `POST` | `/reload?wait=N` | `200 {"reloaded": true, "pid": ..., "duration": ...}`; `409` com `detail` (`busy: true` se havia turno em andamento e `wait` esgotou, ou o erro do código novo) |
| `POST` | `/sessions` | `201 {"session_id": "..."}` |
| `GET` | `/sessions` | `{"sessions": [...]}` |
| `GET` | `/sessions/{id}` | `{"session_id", "history": [{"role", "content"}...]}` ou `404` |
| `GET` | `/sessions/{id}/channel` | `{"session_id", "participants", "cursors", "messages"}` — canal persistente da equipe |
| `POST` | `/sessions/{id}/cancel` | `{"session_id", "cancelled": true\|false}` — cancela o turno em andamento **se ele for desta sessão** (se for de outra, devolve `cancelled: false` sem matar nada) |
| `DELETE` | `/sessions/{id}/history` | limpa chat, canal e memória dos agentes (`200`) ou `404` |
| `POST` | `/sessions/{id}/messages` | corpo `{"message": "...", "auto": false, "allow_dangerous": false, "model": null}` → `{"session_id", "reply", "events", "usage", "stopped_reason", "worker_pid"}` |

Códigos de erro de `/messages`: `404` sessão inexistente, `422` mensagem vazia, `502` turno não concluído (o `detail` traz a causa real, ex.: `llm_error: Falha ao consultar o modelo: 401 ...`), `503` worker indisponível, `504` tempo esgotado (`HARNESS_TURN_TIMEOUT`), `409` turno cancelado.

`/health` e `/status` respondem na hora mesmo com turno longo rodando — trazem também `"job": {"id", "session", "elapsed", "progress", "steps"}` quando há turno em andamento (o `elapsed` é o cronômetro do chat e `steps` são os passos já executados — `{"text": "escreveu nota.txt (0.0s)", "seq": 4}`, até 40; o cliente imprime só os que ainda não viu) e, com `--workers N`, a lista `workers` com o estado de cada slot (pid, plugin, model, job).

Exemplos em PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/health

$s = Invoke-RestMethod -Method Post http://127.0.0.1:8765/sessions -ContentType 'application/json' -Body '{}'
$sid = $s.session_id

Invoke-RestMethod -Method Post "http://127.0.0.1:8765/sessions/$sid/messages" `
  -ContentType 'application/json' -Body (@{ message = 'liste os arquivos'; auto = $false } | ConvertTo-Json)

Invoke-RestMethod -Method Post http://127.0.0.1:8765/reload
Invoke-RestMethod http://127.0.0.1:8765/status
```

Protocolo interno supervisor ↔ worker (JSON-lines em stdin/stdout): `ready`, `ping`, `pong`, `job`, `result`, `error`, `shutdown`, `bye`.

---

## Segurança e autorização de comandos

- **Confinamento**: `Workspace.resolve()` bloqueia qualquer caminho que resolva fora do workspace (`Acesso fora do workspace bloqueado: ...`).
- **Limites** de leitura/escrita/edição (`500_000` bytes por padrão) e timeout por comando.
- **Comandos perigosos** nunca são liberados automaticamente; sempre pedem confirmação (ou são bloqueados no serviço):

```
Remove-Item, Remove-ItemProperty, Clear-Content, Format-Volume, Format-Partition,
Clear-Disk, Initialize-Disk, Set-ExecutionPolicy, Restart-Computer, Stop-Computer,
shutdown, diskpart, reg delete/add, del/erase/rmdir, rd, git clean, git reset --hard,
git push --force/-f, git branch -D, git checkout -- / git checkout .,
Invoke-Expression/iex, Start-Process, curl|wget | iex/powershell
```

- **Prompt de aprovação** (modo agente único): `--auto` libera comandos comuns e **sempre** pergunta nos perigosos; sem `--auto`, pergunta em todos. `--ask` desliga mesmo que o `.env` ligue.
- **No serviço não existe terminal para perguntar**: comandos perigosos ficam sempre bloqueados e os comuns só passam quando o cliente manda `auto=true` (`client.py --auto`, `/auto on` no chat, ou `HARNESS_AUTO_APPROVE=true` no `.env`). O cliente herda esse padrão do serviço pelo `/status`, então não é preciso repetir `--auto` em cada chat.
- **A negativa é explicada**: quando quem nega é a política (e não o usuário), o modelo recebe o motivo acionável em vez de um "não autorizado" genérico — `Comando bloqueado: o modo automático está desligado. Para liberar comandos comuns use /auto on…` ou `Comando bloqueado: classificado como perigoso. No chat, ligue /auto on e depois /danger on…`. Comando vazio devolve `Comando vazio.` (o erro real não é mais mascarado pela negativa).
- O shell roda com `GIT_TERMINAL_PROMPT=0`, `GIT_PAGER=cat`, `GIT_EDITOR=true`, `PAGER=cat` para não travar esperando entrada do usuário.
- `git commit` e afins são comandos normais (não perigosos): funcionam com autorização — há teste real criando repositório, commitando e lendo `git log` pelo `ToolBox`.
- A API HTTP escuta em `127.0.0.1` por padrão e **não tem autenticação**; não exponha em rede aberta sem colocar algo na frente.

---

## Testes

```powershell
cd C:\Users\Vaio\Downloads\SKYNET\harness
python -m pytest -q          # 384 testes (+1 live, pulado por padrao)
python -m pytest -q tests\test_team_*.py
$env:HARNESS_LIVE = "1"; python -m pytest -q -m live   # chama o OpenRouter real (gasta tokens)
```

O CI (`.github/workflows/ci.yml`) roda a suíte em `windows-latest` com Python 3.13:
`pip install -r requirements.txt` → `--version` nos entrypoints → `python -m pytest -q` →
`tests/test_packaging.py`. É Windows porque `run_command` usa `powershell.exe` e há testes
que executam PowerShell/git de verdade; o teste `live` fica fora do CI (gasta tokens).

| Arquivo | Testes | Cobre |
|---|---:|---|
| `tests/test_mini_harness_*.py` | 104 | workspace, ferramentas, agente, compactacao, limites, cache, configuracao e CLI |
| `tests/test_service_*.py` | 99 | worker, supervisor, reload, API, sessao, cliente e progresso |
| `tests/test_team_*.py` | 40 | canal, memoria e orquestracao multiagente |
| `tests/test_symbols_*.py` | 40 | indice AST, resolucao, referencias e contexto de simbolo |
| `tests/test_retrieval_*.py` | 28 | contexto local, cache, leituras e cobertura |
| `tests/test_loops.py` | 25 | estagnacao, limites explicitos e progresso |
| `tests/test_chatinput.py` | 23 | entrada multi-linha, continuacao e cancelamento |
| `tests/test_toolview.py` | 11 | apresentacao de chamadas e progresso |
| `tests/test_packaging.py` | 10 | dependencias, configuracao, CI e teto de 600 linhas |
| `tests/test_refactor_tooling.py` | 4 | extracao AST e divisao deterministica de testes |
| `tests/test_live.py` | 1 | chamada real opcional ao provedor |

Total: **385 testes coletados**; 384 rodam por padrao e o teste live e ignorado sem `HARNESS_LIVE=1`.

O que é simulado e o que é real:

- **Simulado**: o modelo (nunca chama a rede) — `ScriptedLLM` nos testes de unidade e `FakeLLM` (`--llm fake`) no worker. `FakeLLM` responde `echo: <1ª linha da mensagem> | sys:<hash do prompt de sistema>`; o hash permite observar mudança de plugin/prompt. Mensagem começando com `tool:` faz o `FakeLLM` chamar `list_files` antes de responder.
- **Real**: subprocessos do worker (`python -m mini_harness.service.worker`), PowerShell (`Write-Output 'ola-mundo'`), `git init/config/add/commit/log`, HTTP via `TestClient` e o entrypoint `agent.py --help`.

---

## Logs e diagnóstico

| Onde | Conteúdo |
|---|---|
| `<workspace>/.mini-harness/logs/agent.log` | log do **agente único e do serviço** (mesmo arquivo, rotativo: 5 MB × 3; arquivo recebe `DEBUG`, console só `WARNING` do logger) |
| `GET /status` (ou `/status` no chat) | `alive`, `pid`, `reloads`, `retries`, `last_reload_at`, `last_error`, `service_uptime`, `plugin`, `model`, `job` |
| `stderr` do worker | usado nas mensagens de falha de reload (`stderr: ...`) |

O que o `service.py` grava no log (uma linha por evento, sempre com timestamp):

| Linha | Quando |
|---|---|
| `SERVICE START … llm=… turn_timeout=…s` / `SERVICE END` | início e encerramento do serviço |
| `worker iniciado pid=… modelo=… plugin=…` | worker novo (início, reload ou recuperação de queda) |
| `WATCH <pastas>` / `SERVICE LISTEN http://…` | vigia e porta |
| `HOT RELOAD OK \| worker pid=… em Xs` | troca de versão bem-sucedida |
| `reload falhou: …` / `hot reload adiado: …` | rollback ou turno longo segurando o reload |
| `SESSAO <id> turno inicio \| job=… auto=… danger=… modelo=… \| msg=…` | mensagem recebida |
| `TOOL [agente ]<nome>: <resultado>` / `CANAL <quem> → <para>: <texto>` | cada ferramenta executada e cada mensagem do canal |
| `SESSAO <id> turno ok em Xs \| usage={…}` | fim do turno com duração e tokens |
| `SESSAO <id> turno 502/503/504 (…): <causa>` | falha de turno, com a causa real |
| `CANCEL sessao=… cancelled=…` | pedido de cancelamento |
| `turno … cancelado pelo usuário` / `timeout … job NAO repetido` / `worker caiu durante o turno … repetindo` | política de repetição/cancelamento (avisos) |

Detalhes de formato: resultados multi-linha de ferramenta são **achatados em uma linha** (quebras viram espaço, e o texto é truncado em ~200 caracteres) — nenhum registro escapa do formato `AAAA-MM-DD HH:MM:SS | NÍVEL | mensagem`. O console é forçado para UTF-8 (`configure_console()`), então acentuação aparece correta mesmo em console legado; o `service.py` também liga `line_buffering` para as linhas aparecerem na hora quando o stdout é redirecionado para arquivo. O `--log-level` do serviço controla só o log do **uvicorn** (HTTP); o log do harness é sempre `DEBUG` no arquivo.

---

## Problemas comuns

| Sintoma | Causa / solução |
|---|---|
| `run_command` devolve `Comando bloqueado: o modo automático está desligado…` | o modo auto está desligado: use `/auto on` no chat, `python client.py --auto` / `python agent.py --auto`, ou ponha `HARNESS_AUTO_APPROVE=true` em `harness/.env` (vale para os próximos turnos/processos). Ler, escrever e editar arquivos **não** passam por essa autorização — por isso só o `run_command` é bloqueado |
| `run_command` devolve `Comando bloqueado: classificado como perigoso…` | o comando casou com a lista de perigosos (`Remove-Item`, `del`, `git reset --hard`, `iex`, …). No chat: `/auto on` e depois `/danger on`; no agente único: `--auto` e confirmar o pedido. Nunca é liberado sozinho |
| `run_command` devolve `Comando vazio.` | o comando veio em branco (ou só espaços) |
| `ERRO: OPENROUTER_API_KEY não encontrada` | falta a chave em `harness/.env` (ou no ambiente). Para testar sem rede: `--llm fake` |
| `ERRO: não consegui falar com o serviço ...` | o serviço não está rodando (ou em outra porta): suba `python service.py` ou use `--url` correto |
| `[cliente] serviço ocupado/reiniciando... aguardando...` | worker sendo trocado ou fora do ar — o cliente espera até `--wait` |
| `HTTP 503` | worker indisponível: veja `last_error` em `/status` |
| `HTTP 502` | turno não concluído — o `detail` traz a causa real (`llm_error: Falha ao consultar o modelo: 401 ...`). O cliente **não** repete 502 |
| `HTTP 504` | turno passou de `HARNESS_TURN_TIMEOUT`/`--turn-timeout`; o worker travado é descartado e o job **não** é repetido |
| `ERRO: tempo esgotado esperando o serviço responder (Ns)` | o cliente tinha `--timeout N` e o turno passou disso — o serviço **está de pé** e o turno continua lá. O cliente tenta ler a resposta no histórico antes de mostrar o erro. Use `--timeout 0` (padrão, sem prazo) ou `HARNESS_MAX_TURN_TOKENS`/`HARNESS_MAX_TURNS` para o turno terminar antes |
| `ERRO: Serviço inacessível: …` (só conexão) | o serviço não respondeu à conexão: não está rodando, outra porta, ou o processo morreu (veja `.mini-harness/logs/agent.log`; `exit code 3221225786` = o console recebeu Ctrl+C) |
| `HTTP 409` no `/messages` | turno cancelado (por `/cancel` ou Ctrl+C no cliente) |
| Turno "travado", mas `/status` mostra `job.elapsed` subindo | é o turno rodando; Ctrl+C no cliente cancela, `/status` em outro terminal mostra o andamento |
| Turno/equipe não termina | não há limite por padrão. Imponha teto: `--max-turns N` (agente), `--max-rounds N` / `MAX_ROUNDS = N` (equipe) ou `HARNESS_MAX_TURNS=N` no `.env`. Contra turno que só relê há a trava de ferramenta/resultado repetido (veja "Limitações conhecidas") |
| `HTTP 409` no reload | código novo inválido; o worker antigo foi mantido e o erro está em `detail.error` |
| Hot reload não dispara | o vigia só olha `plugins/` e `mini_harness/`, com as extensões listadas, e exige o arquivo estável por `--debounce` s. Fora disso use `/reload` |
| `worker encerrou (exit code 1) ... SyntaxError` | plugin/núcleo com erro; o serviço continua servindo com a versão anterior |
| Porta ocupada | troque `--port` no serviço e `--url` no cliente |
| `ModuleNotFoundError: mini_harness` | rode os scripts de dentro da pasta `harness` (eles ajustam o `sys.path`) |
| Acentos trocados no terminal | corrigido por `configure_console()` (UTF-8 + code page 65001). Se persistir, rode `chcp 65001` antes |

---

## Limitações conhecidas

- `max_turns` e rodadas da equipe (`max_rounds`) seguem opcionais. Tokens e chamadas também não têm teto padrão; configure os limites por variável de ambiente quando precisar de um teto operacional.
- **Contexto sob controle no turno**: cada resultado de ferramenta é cortado em `HARNESS_MAX_TOOL_CHARS` (padrão 8000) ao entrar no contexto e só os últimos `HARNESS_TOOL_KEEP_FULL` (padrão 4) ficam inteiros — os anteriores viram `[resultado antigo de <ferramenta> omitido — N caracteres; chame <ferramenta> de novo se precisar]`. A compactação é **em blocos** (não a cada volta) e os **argumentos volumosos** de chamadas antigas (`write_file`, `edit_file`, `batch`) também viram stub — veja "Custo de contexto (tokens)".
- **Contra o turno que não sai do lugar** (o log real já teve 121 iterações e 178 resultados num turno só, com o mesmo arquivo lido 7× e o mesmo comando bloqueado 6×):
  - **ferramenta repetida**: mesma ferramenta com os mesmos argumentos na mesma mensagem não executa de novo — volta `Você já chamou <ferramenta> com estes mesmos argumentos…`;
  - **resultado repetido**: comando diferente com **saída idêntica** à de uma chamada anterior também não conta como informação nova (`Resultado idêntico ao de uma chamada anterior…`). Saída trivial (`EXIT CODE: 0` sem stdout/stderr) não conta;
  - **revivência do cache só uma vez**: quando a compactação troca um resultado por stub, repetir a chamada restaura o texto do cache (sem ler o disco). Isso vale **uma vez**; da segunda em diante volta `Você já releu …` e conta como repetição barrada. E se o arquivo já está inteiro no prompt de sistema (`ARQUIVO EM ESTUDO`/`ARQUIVO(S) CITADO(S)`), não revive nada: volta `Você já chamou …`. Antes, reviver era sempre permitido — num turno real foram 22 revivências em 66 execuções, o mesmo texto voltando ao prompt e custando uma ida ao LLM cada uma;
  - **maratona de leitura** (`READ_MARATHON_LIMIT`, padrão 16): `N` voltas **seguidas** que só leem/buscam/listam — nenhuma escrita, edição, criação de diretório, comando ou mensagem — encerram o turno com `read_marathon`. O freio de estagnação não pega isso (cada volta traz linhas novas = "progresso"); o turno real foi a 41 chamadas ao modelo (2,3 M de tokens de prompt) lendo 55 faixas sem produzir mudança. É parada **macia** e retomável: "peça para continuar se precisar de mais leitura";
  - **prazo do turno**: o agente recebe um prazo (`turn_timeout` − 25 s) e fecha com resposta antes disso (`deadline`) em vez de ser morto pelo supervisor com `HTTP 504` (o worker é descartado e a resposta se perde).
  Todas essas paradas (`deadline`, `read_marathon`, `stagnated`) são **macias**: contam como turno concluído (`ok`), o texto aparece no chat e o histórico é salvo. Continuam sem `AVISO:` injetado no meio do turno — a parada vem como resposta final explicando o motivo.
- **Corte de histórico em bloco**: o payload do job e a memória dos agentes são cortados em blocos (`history.slide_in_blocks`, bloco de 10) em vez de 1 mensagem por turno — o prefixo do prompt fica estável entre cortes, o que deixa o cache do provedor bater. O tamanho pode ficar entre `HARNESS_HISTORY_LIMIT` e `HARNESS_HISTORY_LIMIT + bloco - 1`.
- **Sessões persistidas em JSON, mas não há banco**: cada sessão vira `<workspace>/.mini-harness/sessions/<id>.json` (chat + canal + memória dos agentes) a cada turno; o `service.py` recarrega esses arquivos ao subir. Escrita atômica (arquivo `.tmp` + replace); falha de escrita é ignorada para não derrubar o serviço.
- **Sem streaming token a token**: o turno só devolve a resposta no fim. O que existe é o **andamento por passo** (o worker manda `progress` no protocolo, o `/status` expõe em `job.steps`, o chat imprime cada passo novo) e o cancelamento por Ctrl+C. O texto do modelo não aparece enquanto é gerado.
- **Memória por agente é limitada a `HARNESS_HISTORY_LIMIT` mensagens** (padrão 40; `MAX_AGENT_HISTORY` é só o padrão de `Team`), só `user`/`assistant`; chamadas de ferramenta não são reexecutadas nem guardadas. No agente único, o modelo recebe as últimas `HARNESS_HISTORY_LIMIT` mensagens do chat e o **payload serviço→worker já sai cortado** (alinhado para começar em `user`) — o histórico completo continua visível em `/history` e no JSON da sessão (que cresce sem teto; `/clear` zera).
- **Worker sem estado**: sessões, canal e histórico ficam na memória do serviço.
- **Sem autenticação** na API HTTP (pensada para `127.0.0.1`).
- **Reload não afeta o supervisor**: mudanças em `service/server.py` e `service/manager.py` exigem reiniciar o `service.py`.
- **Concorrência limitada pelos workers**: com `--workers N` rodam no máximo N turnos ao mesmo tempo (o resto entra em fila); cada worker é um processo a mais na memória, e os N são iniciados já no boot do serviço.
- **Licença**: o repositório ainda não tem `LICENSE` — defina uma antes de distribuir.
- **`TestClient`/uvicorn**: `uvicorn` e `httpx` são necessários para subir o serviço e para os testes de API.

---

## Referência rápida

```powershell
cd C:\Users\Vaio\Downloads\SKYNET\harness

# --- iniciar ---
python agent.py                                  # agente único (cwd = workspace)
python agent.py --auto --max-turns 0             # remove o teto explícito; tokens/chamadas seguem limitados
python service.py                                # serviço + hot reload em 127.0.0.1:8765
python service.py --llm fake                     # idem, worker simulado (sem chave)
python service.py --workers 2                    # 2 workers: turnos em paralelo
python client.py --auto                          # chat ligado ao serviço
python team.py "tarefa" --agents dev,revisor     # equipe direto no terminal
python team.py "tarefa" --max-rounds 4           # equipe com teto de rodadas

# --- versão ---
python agent.py --version   # (idem service.py, client.py, team.py) -> mini-harness 0.4.0

# --- limites configuráveis ---
# agente:  --max-turns N        (0 = sem teto) | .env: HARNESS_MAX_TURNS=N
# tokens:  .env: HARNESS_MAX_TURN_TOKENS=N (0/vazio = sem teto)
# chamadas: .env: HARNESS_MAX_MODEL_CALLS=N (0/vazio = sem teto)
# equipe:  --max-rounds N       (0 = sem limite)   |  plugin: MAX_ROUNDS = N   (None/0 = sem limite)

# --- comandos (padrão: bloqueados no serviço/chat) ---
# .env: HARNESS_AUTO_APPROVE=true     (comandos comuns liberados por padrão)
# chat: /auto on | off  e  /danger on | off     agente: --auto (pergunta nos perigosos)

# --- testes ---
python -m pytest -q                              # 384 testes (+1 live pulado)
python -m pytest -q tests/test_packaging.py      # requirements/.env.example/pyproject/CI
$env:HARNESS_LIVE = "1"; python -m pytest -q -m live   # chamada real ao provedor

# --- endpoints ---
# GET  /health   GET /status   POST /reload?wait=N
# POST /sessions   GET /sessions/{id}   GET /sessions/{id}/channel
# POST /sessions/{id}/cancel             (cancela o turno em andamento)
# DELETE /sessions/{id}/history          (limpa chat + canal + memória dos agentes)
# POST /sessions/{id}/messages   {"message": "...", "auto": false,
#                                 "allow_dangerous": false, "model": null}
```

Comandos do chat cliente: `/status`, `/reload [wait]`, `/new`, `/auto [on|off]`,
`/danger [on|off]`, `/model [nome]`, `/cancel`, `/history`, `/channel`, `/clear`,
`/help`, `/exit`.

Arquivos que você edita no dia a dia:

- `harness/plugins/agent_plugin.py` — comportamento do agente/equipe (hot reload pega sozinho)
- `harness/.env` — chave e modelo
- `harness/mini_harness/` — núcleo (reload pega no worker; exige reiniciar o serviço para mudanças no supervisor)
