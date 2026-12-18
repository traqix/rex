//! Gate de aprovacao humana de ponta a ponta (ADR-025).
//!
//! O que se prova aqui e o **comportamento do chassi**, nao a classificacao de risco
//! (isso e unitario em `rex_tools::guard`):
//!
//! - comando destrutivo **nao roda** sem aprovador e explica ao modelo;
//! - a janela recebe `ApprovalRequested`; responder Allow executa, Deny nao;
//! - escrita passa pelo gate no modo `Always` e mostra o **diff** no pedido;
//! - `write_file`/`edit_file` devolvem o diff unificado no resultado;
//! - `REX_APPROVAL=off` desliga o gate por completo;
//! - cancelar o turno nega os pedidos pendentes em vez de esperar o prazo.

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use rex_agent::TurnEvent;
use rex_core::{ApprovalMode, LlmClient, LlmRequest, LlmResponse, RexConfig, ToolCall, Usage};
use rex_llm::ScriptedLlm;
use rex_service::{LlmSource, TurnService};
use rex_tools::FakeShell;

fn temp_dir(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-appr-e2e-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn source(script: Vec<LlmResponse>) -> Arc<dyn LlmSource> {
    let script = Arc::new(Mutex::new(Some(script)));
    Arc::new(move || -> Box<dyn LlmClient> {
        let s = script.lock().unwrap().take().unwrap_or_default();
        Box::new(ScriptedLlm::new(s))
    })
}

/// Modelo que pede um comando destrutivo na 1a volta, guarda o que recebeu e
/// encerra na 2a.
struct PedeDestrutivo {
    vistos: Arc<Mutex<Vec<String>>>,
    chamadas: AtomicUsize,
    comando: String,
}

impl LlmClient for PedeDestrutivo {
    fn complete(&self, req: &LlmRequest) -> rex_core::RexResult<LlmResponse> {
        self.vistos.lock().unwrap().push(
            req.messages
                .iter()
                .map(|m| m.content.clone())
                .collect::<Vec<_>>()
                .join("\n"),
        );
        if self.chamadas.fetch_add(1, Ordering::SeqCst) == 0 {
            return Ok(LlmResponse {
                content: "vou apagar".into(),
                tool_calls: vec![ToolCall {
                    id: "c1".into(),
                    name: "run_command".into(),
                    args: serde_json::json!({"command": self.comando}),
                }],
                usage: Usage {
                    prompt_tokens: 10,
                    completion_tokens: 5,
                    cached_tokens: 0,
                },
            });
        }
        Ok(LlmResponse {
            content: "encerrei".into(),
            tool_calls: vec![],
            usage: Usage {
                prompt_tokens: 5,
                completion_tokens: 2,
                cached_tokens: 0,
            },
        })
    }
}

fn fonte_destrutiva(vistos: Arc<Mutex<Vec<String>>>, comando: &str) -> Arc<dyn LlmSource> {
    let cmd = comando.to_string();
    Arc::new(move || -> Box<dyn LlmClient> {
        Box::new(PedeDestrutivo {
            vistos: Arc::clone(&vistos),
            chamadas: AtomicUsize::new(0),
            comando: cmd.clone(),
        })
    })
}

/// Modelo que pede `write_file` ou `edit_file` na 1a volta, guarda o que recebeu e
/// encerra na 2a.
struct PedeEscrita {
    vistos: Arc<Mutex<Vec<String>>>,
    chamadas: AtomicUsize,
    tool: String,
    args: serde_json::Value,
}

impl LlmClient for PedeEscrita {
    fn complete(&self, req: &LlmRequest) -> rex_core::RexResult<LlmResponse> {
        self.vistos.lock().unwrap().push(
            req.messages
                .iter()
                .map(|m| m.content.clone())
                .collect::<Vec<_>>()
                .join("\n"),
        );
        if self.chamadas.fetch_add(1, Ordering::SeqCst) == 0 {
            return Ok(LlmResponse {
                content: "escrevendo".into(),
                tool_calls: vec![ToolCall {
                    id: "c1".into(),
                    name: self.tool.clone(),
                    args: self.args.clone(),
                }],
                usage: Usage {
                    prompt_tokens: 10,
                    completion_tokens: 5,
                    cached_tokens: 0,
                },
            });
        }
        Ok(LlmResponse {
            content: "encerrei".into(),
            tool_calls: vec![],
            usage: Usage {
                prompt_tokens: 5,
                completion_tokens: 2,
                cached_tokens: 0,
            },
        })
    }
}

fn fonte_escrita(
    vistos: Arc<Mutex<Vec<String>>>,
    tool: &str,
    path: &str,
    payload: &str,
) -> Arc<dyn LlmSource> {
    let args = if tool == "edit_file" {
        serde_json::json!({"path": path, "old_text": "a\n", "new_text": payload})
    } else {
        serde_json::json!({"path": path, "content": payload})
    };
    let tool = tool.to_string();
    Arc::new(move || -> Box<dyn LlmClient> {
        Box::new(PedeEscrita {
            vistos: Arc::clone(&vistos),
            chamadas: AtomicUsize::new(0),
            tool: tool.clone(),
            args: args.clone(),
        })
    })
}

#[test]
fn ninguem_responde_no_prazo_nega_e_informa_o_modelo() {
    let dir = temp_dir("sem-aprovador");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let vistos = Arc::new(Mutex::new(Vec::new()));
    let shell = Arc::new(FakeShell::ok("nao devia rodar"));
    // Default: ApprovalMode::Destructive. A janela existe (mesa), mas ninguem responde:
    // o prazo de espera e encurtado para zero, que e o mesmo que "sem janela".
    let cfg = RexConfig::new(&dir);
    let svc = TurnService::new(
        cfg,
        fonte_destrutiva(Arc::clone(&vistos), "rm -rf build"),
        shell.clone(),
    );
    svc.approval().set_timeout(std::time::Duration::ZERO);

    let report = svc.run_turn("apague build", |_| {}).expect("turno");
    assert_eq!(
        shell.calls.load(Ordering::SeqCst),
        0,
        "o shell nao podia ser executado"
    );
    assert_eq!(report.stop.as_str(), "completed");
    let prompts = vistos.lock().unwrap();
    assert!(
        prompts
            .iter()
            .any(|p| p.contains("APROVACAO NEGADA") || p.contains("APROVACAO NECESSARIA")),
        "o modelo devia ver que faltou aprovacao: {:?}",
        prompts
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn permitir_na_janela_deixa_o_comando_rodar() {
    let dir = temp_dir("allow");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let vistos = Arc::new(Mutex::new(Vec::new()));
    let shell = Arc::new(FakeShell::ok("apagado"));
    let svc = TurnService::new(
        RexConfig::new(&dir),
        fonte_destrutiva(Arc::clone(&vistos), "rm -rf build"),
        shell.clone(),
    );

    let pedidos = Arc::new(AtomicUsize::new(0));
    let bag = Arc::clone(&pedidos);
    let svc_reply = svc.clone();
    let report = svc
        .run_turn("apague build", move |ev| {
            if let TurnEvent::ApprovalRequested {
                id,
                what,
                summary,
                detail,
            } = ev
            {
                assert_eq!(what, "command");
                assert!(summary.contains("rm recursivo"), "{summary}");
                assert!(detail.contains("rm -rf build"), "{detail}");
                bag.fetch_add(1, Ordering::SeqCst);
                assert!(svc_reply.respond_approval(id, true), "o pedido existia");
            }
        })
        .expect("turno");
    assert_eq!(
        pedidos.load(Ordering::SeqCst),
        1,
        "a janela recebeu exatamente um pedido"
    );
    assert_eq!(
        shell.calls.load(Ordering::SeqCst),
        1,
        "o comando aprovado rodou"
    );
    assert_eq!(report.stop.as_str(), "completed");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn negar_impede_o_comando_e_informa_o_modelo() {
    let dir = temp_dir("deny");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let vistos = Arc::new(Mutex::new(Vec::new()));
    let shell = Arc::new(FakeShell::ok("nao devia rodar"));
    let svc = TurnService::new(
        RexConfig::new(&dir),
        fonte_destrutiva(Arc::clone(&vistos), "git reset --hard"),
        shell.clone(),
    );

    let svc_reply = svc.clone();
    let _ = svc
        .run_turn("resete", move |ev| {
            if let TurnEvent::ApprovalRequested { id, .. } = ev {
                svc_reply.respond_approval(id, false);
            }
        })
        .expect("turno");
    assert_eq!(shell.calls.load(Ordering::SeqCst), 0, "negado nao executa");
    let prompts = vistos.lock().unwrap();
    assert!(
        prompts.iter().any(|p| p.contains("APROVACAO NEGADA")),
        "o modelo devia ver a negativa: {:?}",
        prompts
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn approval_off_desliga_o_gate_por_completo() {
    let dir = temp_dir("off");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let mut cfg = RexConfig::new(&dir);
    cfg.approval = ApprovalMode::Off;
    let shell = Arc::new(FakeShell::ok("apagado"));
    let svc = TurnService::new(
        cfg,
        source(vec![
            ScriptedLlm::tool_turn(
                "apagando",
                vec![ToolCall {
                    id: "c1".into(),
                    name: "run_command".into(),
                    args: serde_json::json!({"command": "rm -rf build"}),
                }],
            ),
            ScriptedLlm::answer("apagado"),
        ]),
        shell.clone(),
    );

    let pedidos = Arc::new(AtomicUsize::new(0));
    let bag = Arc::clone(&pedidos);
    let report = svc
        .run_turn("apague", move |ev| {
            if matches!(ev, TurnEvent::ApprovalRequested { .. }) {
                bag.fetch_add(1, Ordering::SeqCst);
            }
        })
        .expect("turno");
    assert_eq!(
        pedidos.load(Ordering::SeqCst),
        0,
        "modo off nunca pede aprovacao"
    );
    assert_eq!(
        shell.calls.load(Ordering::SeqCst),
        1,
        "o comando roda direto"
    );
    assert_eq!(report.answer, "apagado");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn modo_always_pede_aprovacao_de_escrita_com_diff() {
    let dir = temp_dir("always");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let mut cfg = RexConfig::new(&dir);
    cfg.approval = ApprovalMode::Always;
    let svc = TurnService::new(
        cfg,
        source(vec![
            ScriptedLlm::tool_turn(
                "escrevendo",
                vec![ToolCall {
                    id: "c1".into(),
                    name: "write_file".into(),
                    args: serde_json::json!({"path": "notas.md", "content": "linha nova\n"}),
                }],
            ),
            ScriptedLlm::answer("escrevi"),
        ]),
        Arc::new(FakeShell::ok("ok")),
    );

    let detalhe = Arc::new(Mutex::new(String::new()));
    let bag = Arc::clone(&detalhe);
    let svc_reply = svc.clone();
    let _ = svc
        .run_turn("crie notas.md", move |ev| {
            if let TurnEvent::ApprovalRequested {
                id, what, detail, ..
            } = ev
            {
                assert_eq!(
                    what, "write_file",
                    "o pedido diz qual ferramenta quer escrever"
                );
                *bag.lock().unwrap() = detail.clone();
                svc_reply.respond_approval(id, true);
            }
        })
        .expect("turno");

    let d = detalhe.lock().unwrap();
    assert!(d.contains("notas.md"), "o pedido identifica o arquivo: {d}");
    assert!(d.contains("+linha nova"), "o pedido traz o diff: {d}");
    assert!(
        dir.join("notas.md").exists(),
        "aprovado, o arquivo foi criado"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn write_e_edit_devolvem_o_diff_no_resultado_ao_modelo() {
    let dir = temp_dir("diff");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let mut cfg = RexConfig::new(&dir);
    cfg.approval = ApprovalMode::Off;
    let vistos = Arc::new(Mutex::new(Vec::new()));

    // Turno 1: write_file. O modelo recebe o diff unificado do que escreveu.
    let svc = TurnService::new(
        cfg.clone(),
        fonte_escrita(Arc::clone(&vistos), "write_file", "notas.md", "a\nb\n"),
        Arc::new(FakeShell::ok("ok")),
    );
    let _ = svc.run_turn("crie notas.md", |_| {}).expect("turno 1");
    assert_eq!(
        std::fs::read_to_string(dir.join("notas.md")).unwrap(),
        "a\nb\n"
    );
    {
        let prompts = vistos.lock().unwrap();
        let ultimo = prompts.last().expect("prompt do turno 1");
        assert!(
            ultimo.contains("escrito notas.md"),
            "resultado da escrita: {ultimo}"
        );
        assert!(ultimo.contains("+a"), "o diff traz a linha nova: {ultimo}");
    }

    // Turno 2: edit_file. O diff traz a remocao e a adicao.
    let svc2 = TurnService::new(
        cfg,
        fonte_escrita(Arc::clone(&vistos), "edit_file", "notas.md", "A\n"),
        Arc::new(FakeShell::ok("ok")),
    );
    let _ = svc2.run_turn("troque a por A", |_| {}).expect("turno 2");
    assert_eq!(
        std::fs::read_to_string(dir.join("notas.md")).unwrap(),
        "A\nb\n"
    );
    let prompts = vistos.lock().unwrap();
    let ultimo = prompts.last().expect("prompt do turno 2");
    assert!(
        ultimo.contains("-a"),
        "o diff traz a linha removida: {ultimo}"
    );
    assert!(ultimo.contains("+A"), "o diff traz a linha nova: {ultimo}");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn cancelar_nega_pedidos_pendentes_em_vez_de_esperar_o_prazo() {
    let dir = temp_dir("cancel");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let vistos = Arc::new(Mutex::new(Vec::new()));
    let shell = Arc::new(FakeShell::ok("nao devia rodar"));
    let flag = Arc::new(AtomicBool::new(false));
    let svc = TurnService::new(
        RexConfig::new(&dir),
        fonte_destrutiva(Arc::clone(&vistos), "rm -rf build"),
        shell.clone(),
    )
    .with_cancel_flag(Arc::clone(&flag));

    // A janela nunca responde; ao receber o pedido, o usuario manda parar.
    let svc_reply = svc.clone();
    let flag_ui = Arc::clone(&flag);
    let _ = svc
        .run_turn("apague", move |ev| {
            if matches!(ev, TurnEvent::ApprovalRequested { .. }) {
                flag_ui.store(true, Ordering::SeqCst);
                svc_reply.cancel();
                // Nao responde: quem tem de soltar a thread e o cancelamento.
            }
        })
        .expect("turno");
    assert_eq!(
        shell.calls.load(Ordering::SeqCst),
        0,
        "cancelado nao executa"
    );
    assert!(!svc.is_running(), "o turno soltou a thread");
    let _ = std::fs::remove_dir_all(&dir);
}
