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
