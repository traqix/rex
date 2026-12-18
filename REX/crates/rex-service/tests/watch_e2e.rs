//! Fim a fim do vigia nativo (F7.6, ADR-019).
//!
//! O que se prova: com o servico aberto, o indice se atualiza **sozinho** quando o disco
//! muda; o turno seguinte ja encontra o indice pronto (nao e ele que paga a varredura); e
//! o motor escolhido e observavel (`Engine::Native` quando o sistema permite).

use std::sync::Arc;
use std::time::Duration;

use rex_agent::turn::Agent;
use rex_core::RexConfig;
use rex_index::watch::Engine;
use rex_llm::scripted::ScriptedLlm;
use rex_service::{LlmSource, TurnService};
use rex_tools::shell::FakeShell;

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_watch_{nome}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    std::fs::write(dir.join("src/a.rs"), "pub fn alpha() {}\n").unwrap();
    dir
}

/// Fonte de modelo que apenas responde (0 tool_calls): o turno nao gastaria volta.
struct Responde;
impl LlmSource for Responde {
    fn create(&self) -> Box<dyn rex_core::LlmClient> {
        Box::new(ScriptedLlm::new(vec![ScriptedLlm::answer("ok")]))
    }
}

fn cfg_em(dir: &std::path::Path) -> RexConfig {
    let mut cfg = RexConfig::default();
    cfg.workspace = dir.to_path_buf();
    cfg
}

fn esperar(ate: impl Fn() -> bool) -> bool {
    for _ in 0..200 {
        if ate() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
    false
}

#[test]
fn servico_sobe_vigia_nativo_e_o_indice_se_atualiza_sozinho() {
    let dir = workspace("nativo");
    let cfg = cfg_em(&dir);
    let svc = TurnService::new(
        cfg.clone(),
        Arc::new(Responde),
        Arc::new(FakeShell::ok("ok")),
    );
    let handle = svc.index_handle();
    handle.refresh();
    let watcher = svc.watch_index(1_500);
    assert_eq!(
        watcher.engine(),
        Engine::Native,
        "motor nativo nestas plataformas"
    );

    // O arquivo aparece enquanto "a janela esta aberta": o vigia deve pegar sozinho.
    std::fs::write(dir.join("src/b.rs"), "pub fn beta() {}\npub fn gama() {}\n").unwrap();
    assert!(
        esperar(|| handle.stats().symbols == 3),
        "o vigia nativo deveria ter indexado (simbolos {})",
        handle.stats().symbols
    );
    assert!(watcher.check(), "check() avisa que o indice mudou");
    drop(watcher);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn turno_seguinte_nao_paga_a_varredura_que_o_vigia_ja_fez() {
    let dir = workspace("pronto");
    let mut cfg = cfg_em(&dir);
    cfg.web_enabled = false;
    let handle = Arc::new(rex_index::IndexHandle::new(&dir));
    handle.refresh();
    let watcher = handle.start_watch(1_500);

    std::fs::write(dir.join("src/b.rs"), "pub fn beta() {}\n").unwrap();
    assert!(esperar(|| handle.stats().symbols == 2), "vigia atualizou");

    // O turno roda com o indice ja atualizado: nada a re-parsear.
    let tools = rex_tools::registry::ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(
        cfg,
        Box::new(ScriptedLlm::new(vec![ScriptedLlm::answer("pronto")])),
        tools,
    )
    .with_index(Arc::clone(&handle));
    let metrics = agent.run_turn("explique beta").unwrap().metrics;
    assert_eq!(
        metrics.index_parsed, 0,
        "o vigia ja tinha indexado: {metrics:?}"
    );
    assert_eq!(
        metrics.index_reused, 2,
        "os dois fontes vieram do indice vivo: {metrics:?}"
    );
    drop(watcher);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn vigia_para_quando_o_ultimo_arc_cai() {
    let dir = workspace("para");
    let handle = Arc::new(rex_index::IndexHandle::new(&dir));
    handle.refresh();
    let watcher = handle.start_watch(20);
    drop(watcher);
    let base = handle.generation();
    std::fs::write(dir.join("src/c.rs"), "pub fn c() {}\n").unwrap();
    std::thread::sleep(Duration::from_millis(600));
    assert_eq!(
        handle.generation(),
        base,
        "sem vigia vivo, ninguem chama refresh (gen {})",
        handle.generation()
    );
    let _ = std::fs::remove_dir_all(&dir);
}
