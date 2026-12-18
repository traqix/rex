//! Fim a fim do grafo de referencias (F7.7 / ADR-020).
//!
//! A promessa: quando o pedido nomeia um simbolo, o chassi ja sabe — sem LLM —
//! **quem o usa** e entrega isso em `messages[0]` antes da primeira volta. Se
//! este teste quebrar, o modelo voltou a gastar chamadas para descobrir o que
//! o indice local ja sabia.

use std::sync::{Arc, Mutex};

use rex_agent::Agent;
use rex_budget::meter::StopReason;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult};
use rex_index::IndexHandle;
use rex_tools::{FakeShell, ToolContext};

struct Captura {
    prompts: Mutex<Vec<String>>,
}

impl LlmClient for Captura {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        let todo = req
            .messages
            .iter()
            .map(|m| m.content.as_str())
            .collect::<Vec<_>>()
            .join("\n");
        self.prompts.lock().unwrap().push(todo);
        Ok(LlmResponse::default())
    }
}

struct Sharing(Arc<Captura>);

impl LlmClient for Sharing {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        self.0.complete(req)
    }
}

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-impact-e2e-{nome}"));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    dir
}

fn rodar(dir: &std::path::Path, query: &str) -> (rex_agent::Metrics, Vec<String>, StopReason) {
    let cfg = RexConfig::new(dir);
    let llm = Arc::new(Captura {
        prompts: Mutex::new(Vec::new()),
    });
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(Sharing(Arc::clone(&llm))), tools);
    let out = agent.run_turn(query).expect("turno roda");
    let prompts = llm.prompts.lock().unwrap().clone();
    (out.metrics, prompts, out.stop)
}

#[test]
fn pedido_que_nomeia_simbolo_chega_com_quem_o_usa() {
    let dir = workspace("quem-usa");
    std::fs::write(
        dir.join("src/retry.rs"),
        "pub fn retry_after() -> u64 {\n    2\n}\n",
    )
    .unwrap();
    std::fs::write(
        dir.join("src/client.rs"),
        "use crate::retry::retry_after;\n\npub fn call() {\n    let _ = retry_after();\n}\n",
    )
    .unwrap();

    let (metrics, prompts, stop) = rodar(&dir, "ajuste o retry_after do cliente");

    assert_eq!(stop, StopReason::Completed);
    let primeiro = &prompts[0];
    assert!(
        primeiro.contains("IMPACTO"),
        "sem bloco de impacto no prompt:\n{primeiro}"
    );
    assert!(
        primeiro.contains("retry_after"),
        "o simbolo pedido devia aparecer no impacto"
    );
    assert!(
        primeiro.contains("src/client.rs"),
        "quem usa (client.rs) devia estar listado:\n{primeiro}"
    );
    assert!(
        metrics.anticipated_refs >= 1,
        "metrica de impacto devia contar arquivos afetados: {:?}",
        metrics
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn impacto_entra_antes_da_primeira_volta_sem_gastar_chamada() {
    let dir = workspace("sem-volta");
    std::fs::write(
        dir.join("src/a.rs"),
        "pub fn calcular() -> i32 {\n    1\n}\n",
    )
    .unwrap();
    std::fs::write(
        dir.join("src/b.rs"),
        "pub fn run() {\n    let _ = calcular();\n}\n",
    )
    .unwrap();

    let (metrics, prompts, _stop) = rodar(&dir, "mostre calcular");

    // Uma unica chamada: o impacto veio de graca junto do prompt.
    assert_eq!(
        prompts.len(),
        1,
        "nao devia gastar volta para descobrir o impacto"
    );
    assert_eq!(metrics.tool_calls, 0);
    assert!(prompts[0].contains("src/b.rs"), "{}", prompts[0]);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn indice_vivo_reflete_impacto_novo_depois_de_editar_com_vigia() {
    let dir = workspace("vigia");
    std::fs::write(dir.join("src/x.rs"), "pub fn alvo() {}\n").unwrap();

    let handle = Arc::new(IndexHandle::new(&dir));
    handle.refresh();

    let cfg = RexConfig::new(&dir);
    let llm = Arc::new(Captura {
        prompts: Mutex::new(Vec::new()),
    });
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent =
        Agent::new(cfg, Box::new(Sharing(Arc::clone(&llm))), tools).with_index(Arc::clone(&handle));
    let _ = agent.run_turn("mude o alvo").expect("turno roda");
    let antes = llm.prompts.lock().unwrap().clone();
    assert!(
        !antes[0].contains("src/y.rs"),
        "y.rs ainda nao existe em disco"
    );

    // Agora um arquivo novo passa a usar o simbolo.
    std::fs::write(dir.join("src/y.rs"), "pub fn chama() {\n    alvo();\n}\n").unwrap();

    let llm2 = Arc::new(Captura {
        prompts: Mutex::new(Vec::new()),
    });
    let cfg2 = RexConfig::new(&dir);
    let tools2 = ToolContext::new(
        cfg2.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent2 = Agent::new(cfg2, Box::new(Sharing(Arc::clone(&llm2))), tools2)
        .with_index(Arc::clone(&handle));
    let out = agent2.run_turn("mude o alvo").expect("turno roda");

    let depois = llm2.prompts.lock().unwrap().clone();
    assert!(
        depois[0].contains("src/y.rs"),
        "o impacto devia refletir o novo usuario:\n{}",
        depois[0]
    );
    assert!(out.metrics.anticipated_refs >= 1, "{:?}", out.metrics);
    let _ = std::fs::remove_dir_all(&dir);
}
