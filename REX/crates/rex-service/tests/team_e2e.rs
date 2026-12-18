//! Fim a fim do multi-agente (F7.13 / ADR-027): dois papeis, canal tipado e
//! **ferramentas de verdade** — o `dev` escreve no disco e o `revisor` le o que
//! foi escrito, pela mensagem `handoff`, na rodada seguinte.
//!
//! O que se prova: o canal carrega a tarefa (`handoff`), o roteiro de rodadas
//! acorda so quem tem mensagem nao lida, e o trabalho de um aparece no disco para
//! o outro — sem nenhum atalho de teste (nada de dublê de workspace).

use std::sync::{Arc, Mutex};

use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult, ToolCall};
use rex_team::{default_team, LlmFactory, Team, STOP_MAX_ROUNDS};
use rex_tools::ToolContext;

/// Modelo roteirizado que **tambem anota** os prompts recebidos.
struct Gravador {
    fila: Mutex<Vec<LlmResponse>>,
    prompts: Arc<Mutex<Vec<String>>>,
}

impl LlmClient for Gravador {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        let todo = req
            .messages
            .iter()
            .map(|m| m.content.as_str())
            .collect::<Vec<_>>()
            .join("\n");
        self.prompts.lock().unwrap().push(todo);
        let mut fila = self.fila.lock().unwrap();
        if fila.is_empty() {
            return Ok(LlmResponse::default());
        }
        Ok(fila.remove(0))
    }
}

/// Fabrica: cada agente recebe o proprio roteiro; tudo o que chega ao modelo
/// fica gravado em `prompts` para as assercoes.
fn fabrica(
    roteiros: Vec<(&'static str, Vec<LlmResponse>)>,
) -> (Arc<dyn LlmFactory>, Arc<Mutex<Vec<String>>>) {
    let prompts = Arc::new(Mutex::new(Vec::new()));
    let roteiros: Vec<(String, Vec<LlmResponse>)> = roteiros
        .into_iter()
        .map(|(n, s)| (n.to_string(), s))
        .collect();
    let prompts_for_factory = Arc::clone(&prompts);
    let f = move |name: &str| -> Box<dyn LlmClient> {
        let fila = roteiros
            .iter()
            .find(|(n, _)| n == name)
            .map(|(_, s)| s.clone())
            .unwrap_or_default();
        Box::new(Gravador {
            fila: Mutex::new(fila),
            prompts: Arc::clone(&prompts_for_factory),
        })
    };
    (Arc::new(f), prompts)
}

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-team-e2e-{nome}"));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn resposta(calls: Vec<ToolCall>) -> LlmResponse {
    rex_llm::ScriptedLlm::tool_turn("", calls)
}

#[test]
fn dev_escreve_o_revisor_le_o_arquivo_pela_mensagem_handoff() {
    let dir = workspace("handoff");
    let cfg = RexConfig::new(&dir);

    let (llm, prompts) = fabrica(vec![
        (
            "dev",
            vec![
                resposta(vec![
                    ToolCall {
                        id: "c1".into(),
                        name: "write_file".into(),
                        args: serde_json::json!({
                            "path": "notas.md",
                            "content": "# resumo\no canal carrega a tarefa\n"
                        }),
                    },
                    ToolCall {
                        id: "c2".into(),
                        name: "send_message".into(),
                        args: serde_json::json!({
                            "to": ["revisor"],
                            "kind": "handoff",
                            "content": "escrevi notas.md, revise por favor"
                        }),
                    },
                ]),
                rex_llm::ScriptedLlm::answer("implementei e avisei o revisor"),
            ],
        ),
        (
            "revisor",
            vec![
                // rodada 1: ainda nao chegou nada -> responde e sai.
                rex_llm::ScriptedLlm::answer("aguardando o dev"),
                // rodada 2 (tem mensagem nao lida): le o que o dev escreveu.
                resposta(vec![ToolCall {
                    id: "c3".into(),
                    name: "read_file".into(),
                    args: serde_json::json!({"path": "notas.md"}),
                }]),
                rex_llm::ScriptedLlm::answer("revisado: o arquivo esta correto"),
            ],
        ),
    ]);

    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(rex_tools::FakeShell::ok("ok")),
    );
    // `revisor` vem ANTES de `dev` na lista: e isso que faz a mensagem do dev
    // chegar depois da vez do revisor e so acorda-lo na rodada seguinte
    // (mesma semantica do `team.py`: quem vem depois na mesma rodada ja le).
    let papeis: Vec<_> = default_team().into_iter().rev().collect();
    let team = Team::new(cfg, papeis, llm, tools).unwrap();
    let res = team
        .run("escreva notas.md e peca revisao ao revisor")
        .unwrap();

    assert!(
        res.completed(),
        "parada: {} · {}",
        res.stopped_reason,
        res.transcript()
    );
    assert_eq!(res.rounds, 2, "rodada 1 todos, rodada 2 so o revisor");
    // O disco de verdade tem o arquivo escrito pelo dev.
    let escrito = std::fs::read_to_string(dir.join("notas.md")).expect("notas.md deveria existir");
    assert!(escrito.contains("o canal carrega a tarefa"), "{escrito}");
    // O canal registrou o handoff com tipo.
    assert!(res.transcript().contains("handoff"), "{}", res.transcript());
    assert!(
        res.transcript().contains("dev -> revisor"),
        "{}",
        res.transcript()
    );
    // O revisor recebeu a mensagem no prompt da rodada 2 (nao na rodada 1).
    let todos: Vec<String> = prompts.lock().unwrap().clone();
    let do_revisor: Vec<&String> = todos
        .iter()
        .filter(|p| p.contains("Voce e 'revisor'"))
        .collect();
    assert!(
        do_revisor[0].contains("aguardando") || !do_revisor[0].contains("notas.md, revise"),
        "rodada 1 do revisor nao deveria trazer a mensagem do dev: {}",
        do_revisor[0]
    );
    assert!(
        do_revisor
            .iter()
            .any(|p| p.contains("escrevi notas.md, revise por favor")),
        "a mensagem do dev devia chegar ao prompt do revisor"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn so_quem_tem_mensagem_nao_lida_roda_na_rodada_seguinte() {
    let dir = workspace("acorda");
    let cfg = RexConfig::new(&dir);

    // O dev manda UM recado e para; o revisor responde uma vez (done) e para.
    let (llm, _prompts) = fabrica(vec![
        (
            "dev",
            vec![
                resposta(vec![ToolCall {
                    id: "c1".into(),
                    name: "send_message".into(),
                    args: serde_json::json!({"to": ["revisor"], "kind": "ask", "content": "qual arquivo?"}),
                }]),
                rex_llm::ScriptedLlm::answer("perguntei ao revisor"),
            ],
        ),
        (
            "revisor",
            vec![
                rex_llm::ScriptedLlm::answer("sem mensagem ainda"),
                rex_llm::ScriptedLlm::answer("respondendo a pergunta"),
            ],
        ),
    ]);

    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(rex_tools::FakeShell::ok("ok")),
    );
    // De novo: `revisor` primeiro para o recado do `dev` valer para a rodada 2.
    let papeis: Vec<_> = default_team().into_iter().rev().collect();
    let res = Team::new(cfg, papeis, llm, tools)
        .unwrap()
        .run("pergunte e receba")
        .unwrap();

    assert!(
        res.completed(),
        "parada: {} · {}",
        res.stopped_reason,
        res.transcript()
    );
    // 2 agentes na rodada 1 + 1 revisor na rodada 2 = 3 turnos.
    assert_eq!(res.turns, 3, "turnos: {} · {}", res.turns, res.transcript());
    assert_eq!(res.rounds, 2);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn bate_teto_de_rodadas_quando_o_canal_nunca_fica_vazio() {
    let dir = workspace("teto");
    let cfg = RexConfig::new(&dir);

    // Os dois falam para sempre: sem teto a equipe rodaria indefinidamente.
    let infindavel = || {
        vec![
            resposta(vec![ToolCall {
                id: "c1".into(),
                name: "send_message".into(),
                args: serde_json::json!({"to": ["*"], "kind": "note", "content": "ping"}),
            }]),
            rex_llm::ScriptedLlm::answer("falei"),
            resposta(vec![ToolCall {
                id: "c2".into(),
                name: "send_message".into(),
                args: serde_json::json!({"to": ["*"], "kind": "note", "content": "pong"}),
            }]),
            rex_llm::ScriptedLlm::answer("falei de novo"),
            resposta(vec![ToolCall {
                id: "c3".into(),
                name: "send_message".into(),
                args: serde_json::json!({"to": ["*"], "kind": "note", "content": "ping 2"}),
            }]),
            rex_llm::ScriptedLlm::answer("falei mais"),
        ]
    };
    let (llm, _prompts) = fabrica(vec![("dev", infindavel()), ("revisor", infindavel())]);

    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(rex_tools::FakeShell::ok("ok")),
    );
    let res = Team::new(cfg, default_team(), llm, tools)
        .unwrap()
        .with_max_rounds(Some(2))
        .with_round_ceiling(0)
        .run("converse para sempre")
        .unwrap();

    assert_eq!(
        res.stopped_reason,
        STOP_MAX_ROUNDS,
        "{:?}",
        res.transcript()
    );
    assert_eq!(res.rounds, 2);
    assert!(!res.completed());
    let _ = std::fs::remove_dir_all(&dir);
}
