//! Historico e sessoes de ponta a ponta (ADR-024).
//!
//! O que se prova aqui nao e o formato do `.jsonl` (isso e unitario no crate
//! `rex-session`), e sim o **comportamento do chassi**:
//!
//! - um turno grava pedido, ferramentas e parada no arquivo da sessao;
//! - o turno seguinte da mesma sessao recebe a retomada no prompt;
//! - a retomada e **resumo**: nao carrega resultado de ferramenta (o disco mudou);
//! - sessao nova nao herda a anterior;
//! - `sessions_enabled = false` desliga tudo.

use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, ToolCall, Usage};
use rex_llm::ScriptedLlm;
use rex_service::{LlmSource, TurnService};
use rex_tools::FakeShell;

fn temp_dir(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-sess-e2e-{tag}-{}", std::process::id()));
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

/// Modelo que guarda o prompt de cada chamada e responde sem ferramenta.
struct Grava {
    vistos: Arc<Mutex<Vec<String>>>,
}

impl LlmClient for Grava {
    fn complete(&self, req: &LlmRequest) -> rex_core::RexResult<LlmResponse> {
        let texto: String = req
            .messages
            .iter()
            .map(|m| m.content.clone())
            .collect::<Vec<_>>()
            .join("\n");
        self.vistos.lock().unwrap().push(texto);
        Ok(LlmResponse {
            content: "anotado".into(),
            tool_calls: vec![],
            usage: Usage {
                prompt_tokens: 10,
                completion_tokens: 5,
                cached_tokens: 0,
            },
        })
    }
}

#[test]
fn turno_grava_sessao_e_o_seguinte_recebe_a_retomada() {
    let dir = temp_dir("retomada");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let cfg = RexConfig::new(&dir);

    // Turno 1: le a.rs e responde.
    let svc = TurnService::new(
        cfg.clone(),
        source(vec![
            ScriptedLlm::tool_turn(
                "vou ler",
                vec![ToolCall {
                    id: "c1".into(),
                    name: "read_file".into(),
                    args: serde_json::json!({"path": "a.rs"}),
                }],
            ),
            ScriptedLlm::answer("li a.rs e ele tem hello"),
        ]),
        Arc::new(FakeShell::ok("ok")),
    );
    let report = svc.run_turn("leia a.rs", |_| {}).expect("turno 1");
    let sid = report.session.clone().expect("sessao gravada");
    assert!(!sid.is_empty());

    let path = rex_session::Session::path_of(&dir, &sid);
    assert!(path.exists(), "arquivo da sessao: {path:?}");
    let linhas = rex_session::read(&path);
    assert!(linhas
        .iter()
        .any(|l| matches!(l, rex_session::Line::User { text } if text == "leia a.rs")));
    assert!(linhas.iter().any(|l| matches!(l, rex_session::Line::Tool { name, target, .. } if name == "read_file" && target.as_deref() == Some("a.rs"))));
    assert!(linhas
        .iter()
        .any(|l| matches!(l, rex_session::Line::Stop { reason, .. } if reason == "completed")));

    // Turno 2: o prompt tem de carregar o resumo do turno 1.
    let vistos = Arc::new(Mutex::new(Vec::new()));
    let bag = Arc::clone(&vistos);
    let svc2 = TurnService::new(
        cfg,
        Arc::new(move || -> Box<dyn LlmClient> {
            Box::new(Grava {
                vistos: Arc::clone(&bag),
            })
        }),
        Arc::new(FakeShell::ok("ok")),
    );
    let r2 = svc2.run_turn("e agora?", |_| {}).expect("turno 2");
    assert_eq!(r2.session.as_deref(), Some(sid.as_str()), "mesma sessao");
    assert!(r2.metrics.resumed_chars > 0, "retomada entrou no prompt");

    let prompts = vistos.lock().unwrap();
    let p = prompts.first().expect("uma chamada ao modelo");
    assert!(p.contains("HISTORICO DA SESSAO"), "{p}");
    assert!(p.contains("leia a.rs"), "o pedido anterior volta: {p}");
    assert!(
        p.contains("li a.rs e ele tem hello"),
        "a resposta anterior volta: {p}"
    );
    // Retomada e resumo: resultado de ferramenta NAO volta (o disco mudou).
    assert!(
        !p.contains("[read_file]"),
        "resultado de ferramenta nao entra: {p}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn sessao_nova_nao_herda_a_anterior() {
    let dir = temp_dir("nova");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let cfg = RexConfig::new(&dir);

    let svc = TurnService::new(
        cfg.clone(),
        source(vec![ScriptedLlm::answer("primeira")]),
        Arc::new(FakeShell::ok("ok")),
    );
    let r1 = svc.run_turn("pedido da sessao antiga", |_| {}).expect("r1");
    let antiga = r1.session.clone().expect("sessao");

    let nova = svc.new_session(None).expect("sessao nova");
    assert_ne!(nova, antiga);

    let vistos = Arc::new(Mutex::new(Vec::new()));
    let bag = Arc::clone(&vistos);
    let svc2 = TurnService::new(
        cfg,
        Arc::new(move || -> Box<dyn LlmClient> {
            Box::new(Grava {
                vistos: Arc::clone(&bag),
            })
        }),
        Arc::new(FakeShell::ok("ok")),
    );
    svc2.new_session(Some(&nova));
    let r2 = svc2.run_turn("pedido novo", |_| {}).expect("r2");
    assert_eq!(r2.session.as_deref(), Some(nova.as_str()));
    assert_eq!(r2.metrics.resumed_chars, 0, "sessao nova nao tem historico");

    let prompts = vistos.lock().unwrap();
    assert!(
        !prompts[0].contains("HISTORICO DA SESSAO"),
        "{}",
        prompts[0]
    );
    assert!(!prompts[0].contains("sessao antiga"), "{}", prompts[0]);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn historico_desligado_nao_escreve_nada() {
    let dir = temp_dir("off");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let mut cfg = RexConfig::new(&dir);
    cfg.sessions_enabled = false;

    let svc = TurnService::new(
        cfg,
        source(vec![ScriptedLlm::answer("sem log")]),
        Arc::new(FakeShell::ok("ok")),
    );
    let report = svc.run_turn("nao grave", |_| {}).expect("turno");
    assert!(report.session.is_none(), "sem sessao quando desligado");
    assert!(
        rex_session::list(&dir).is_empty(),
        "nenhum .jsonl deveria existir: {:?}",
        rex_session::list(&dir)
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn cancelamento_tambem_fecha_o_turno_no_historico() {
    let dir = temp_dir("cancel");
    std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
    let cfg = RexConfig::new(&dir);
    let flag = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let f = Arc::clone(&flag);

    // Modelo pede ferramenta e aciona o cancelamento na 1a chamada.
    struct Cancela {
        flag: Arc<std::sync::atomic::AtomicBool>,
        n: std::sync::atomic::AtomicUsize,
    }
    impl LlmClient for Cancela {
        fn complete(&self, _req: &LlmRequest) -> rex_core::RexResult<LlmResponse> {
            let k = self.n.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            if k == 0 {
                self.flag.store(true, std::sync::atomic::Ordering::SeqCst);
            }
            Ok(LlmResponse {
                content: "loop".into(),
                tool_calls: vec![ToolCall {
                    id: format!("c{k}"),
                    name: "list_files".into(),
                    args: serde_json::json!({"path": "."}),
                }],
                usage: Usage {
                    prompt_tokens: 1,
                    completion_tokens: 1,
                    cached_tokens: 0,
                },
            })
        }
    }

    let svc = TurnService::new(
        cfg,
        Arc::new(move || -> Box<dyn LlmClient> {
            Box::new(Cancela {
                flag: Arc::clone(&f),
                n: std::sync::atomic::AtomicUsize::new(0),
            })
        }),
        Arc::new(FakeShell::ok("ok")),
    )
    .with_cancel_flag(flag);

    let r = svc.run_turn("cancele", |_| {}).expect("turno");
    let sid = r.session.clone().expect("sessao");
    let linhas = rex_session::read(&rex_session::Session::path_of(&dir, &sid));
    let stop = linhas.iter().find_map(|l| match l {
        rex_session::Line::Stop { reason, .. } => Some(reason.clone()),
        _ => None,
    });
    assert_eq!(stop.as_deref(), Some("cancelled"), "{linhas:?}");
    let _ = std::fs::remove_dir_all(&dir);
}
