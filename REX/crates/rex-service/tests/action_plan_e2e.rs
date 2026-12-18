//! Fim a fim do plano de acao (F7.1): o pedido de escrita ja chega ao modelo
//! com alvo resolvido, passo pronto e comando de teste — **sem gastar volta**.
//!
//! O que se prova aqui e o que o §ADR-002 promete: a antecipacao entra em
//! `messages[0]` antes da primeira chamada ao modelo. Se este teste passa, o
//! modelo recebe o plano de graca; se quebrar, o chassi voltou a esperar o LLM
//! decidir o que ja era deterministico.

use std::sync::{Arc, Mutex};

use rex_agent::Agent;
use rex_budget::meter::StopReason;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult};
use rex_tools::{FakeShell, ToolContext};

/// Modelo que so anota o que recebeu e responde em texto (sem pedir ferramenta).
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

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-action-e2e-{nome}"));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    // marcador de projeto Rust -> o plano deve sugerir `cargo test`
    std::fs::write(dir.join("Cargo.toml"), "[package]\nname=\"x\"\n").unwrap();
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

/// Embrulha o `Arc<Captura>` para virar `Box<dyn LlmClient>`.
struct Sharing(Arc<Captura>);

impl LlmClient for Sharing {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        self.0.complete(req)
    }
}

#[test]
fn pedido_de_criar_arquivo_chega_ao_modelo_com_plano_de_acao_na_primeira_volta() {
    let dir = workspace("criar");
    let (metrics, prompts, stop) = rodar(&dir, "crie um arquivo notas.md com o resumo do projeto");

    assert_eq!(stop, StopReason::Completed);
    // O modelo resolveu em UMA volta: nao gastou chamada para descobrir o alvo.
    assert_eq!(prompts.len(), 1, "uma unica chamada ao modelo");
    let primeiro = &prompts[0];
    assert!(
        primeiro.contains("PLANO DE ACAO SUGERIDO"),
        "sem plano no prompt"
    );
    assert!(primeiro.contains("write_file"), "sem o passo de escrita");
    assert!(primeiro.contains("notas.md"), "sem o alvo resolvido");
    assert!(
        primeiro.contains("cargo test"),
        "sem o comando de teste do projeto"
    );
    assert!(
        primeiro.contains("batch"),
        "sem a orientacao de mandar tudo num batch"
    );

    // E as metricas contam o que foi antecipado.
    assert_eq!(
        metrics.anticipated_actions, 2,
        "write_file + run_command: {:?}",
        metrics
    );
    assert_eq!(metrics.action_target.as_deref(), Some("notas.md"));
    assert_eq!(metrics.rounds, 1);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn pedido_de_editar_arquivo_existente_avisa_que_o_conteudo_ja_esta_no_contexto() {
    let dir = workspace("editar");
    std::fs::write(dir.join("lib.rs"), "pub fn um() {}\npub fn dois() {}\n").unwrap();

    let (metrics, prompts, _stop) = rodar(&dir, "corrija lib.rs");
    let primeiro = &prompts[0];
    assert!(
        primeiro.contains("ARQUIVO EM ESTUDO: lib.rs"),
        "o alvo devia entrar inteiro"
    );
    assert!(primeiro.contains("edit_file"), "{}", primeiro);
    assert!(primeiro.contains("nao chame read_file"), "{}", primeiro);
    assert_eq!(metrics.action_target.as_deref(), Some("lib.rs"));
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn pedido_so_de_leitura_nao_ganha_plano_de_acao() {
    let dir = workspace("leitura");
    std::fs::write(dir.join("lib.rs"), "pub fn um() {}\n").unwrap();

    let (metrics, prompts, _stop) = rodar(&dir, "explique como funciona lib.rs");
    assert!(
        !prompts[0].contains("PLANO DE ACAO"),
        "leitura pura nao deve receber plano de escrita"
    );
    assert_eq!(metrics.anticipated_actions, 0);
    assert_eq!(metrics.action_target, None);
    let _ = std::fs::remove_dir_all(&dir);
}
