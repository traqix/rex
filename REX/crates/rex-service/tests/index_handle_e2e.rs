//! Fim a fim do indice vivo (F7.5, ADR-018).
//!
//! O que se prova: entre dois turnos do mesmo agente, so o arquivo que mudou volta
//! ao disco; o cache em `.rex/index.json` vale entre sessoes; e o delta do indice
//! aparece nas metricas do turno (para medir o ganho em vez de supor).
//!
//! Nada aqui usa rede nem LLM: o roteiro responde direto (0 tool_calls).

use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::RexConfig;
use rex_index::IndexHandle;
use rex_llm::scripted::ScriptedLlm;
use rex_tools::registry::ToolContext;
use rex_tools::shell::FakeShell;

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_idx_{nome}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    dir
}

/// Um dois-turnos: cada turno pede so a resposta (sem ferramenta).
fn dois_turnos(
    cfg: &RexConfig,
    handle: Arc<IndexHandle>,
) -> (rex_agent::Metrics, rex_agent::Metrics) {
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let script = vec![
        ScriptedLlm::answer("turno 1"),
        ScriptedLlm::answer("turno 2"),
    ];
    let mut agent =
        Agent::new(cfg.clone(), Box::new(ScriptedLlm::new(script)), tools).with_index(handle);
    let m1 = agent.run_turn("explique alpha").unwrap().metrics;
    let m2 = agent.run_turn("explique beta").unwrap().metrics;
    (m1, m2)
}

#[test]
fn segundo_turno_reaproveita_o_indice_e_so_reparseia_o_que_mudou() {
    let dir = workspace("delta");
    std::fs::write(dir.join("src/a.rs"), "pub fn alpha() {}\n").unwrap();
    std::fs::write(dir.join("src/b.rs"), "pub fn beta() {}\n").unwrap();
    let mut cfg = RexConfig::default();
    cfg.workspace = dir.clone();

    let handle = Arc::new(IndexHandle::new(&dir));
    let (m1, m2) = dois_turnos(&cfg, Arc::clone(&handle));

    assert_eq!(m1.index_parsed, 2, "1o turno le os 2 fontes: {:?}", m1);
    assert_eq!(m1.index_reused, 0, "{:?}", m1);
    assert_eq!(m2.index_parsed, 0, "2o turno nao volta ao disco: {:?}", m2);
    assert_eq!(m2.index_reused, 2, "veio tudo do indice vivo: {:?}", m2);

    // Muda um so: o proximo refresh re-parseia um.
    std::fs::write(dir.join("src/a.rs"), "pub fn alpha() { let _ = 1; }\n").unwrap();
    let d = handle.refresh();
    assert_eq!(d.parsed, 1, "so o que mudou volta ao disco: {d:?}");
    assert_eq!(d.reused, 1, "{d:?}");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn cache_em_disco_vale_entre_sessoes() {
    let dir = workspace("sessao");
    std::fs::write(dir.join("src/a.rs"), "pub fn alpha() {}\n").unwrap();
    let mut cfg = RexConfig::default();
    cfg.workspace = dir.clone();

    // Sessao 1: indexa e grava `.rex/index.json`.
    {
        let handle = Arc::new(IndexHandle::new(&dir));
        let (m1, _) = dois_turnos(&cfg, handle);
        assert_eq!(m1.index_parsed, 1, "{:?}", m1);
    }
    assert!(
        dir.join(".rex/index.json").exists(),
        "o cache do indice tem de ficar em .rex/index.json"
    );

    // Sessao 2: processo novo, cache em disco -> zero leitura de fonte.
    let handle = Arc::new(IndexHandle::new(&dir));
    let (m1, _) = dois_turnos(&cfg, handle);
    assert_eq!(
        m1.index_parsed, 0,
        "sessao nova reaproveita o cache: {:?}",
        m1
    );
    assert_eq!(m1.index_reused, 1, "{:?}", m1);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn metricas_do_indice_aparecem_no_relatorio_do_turno() {
    let dir = workspace("metricas");
    std::fs::write(dir.join("src/a.rs"), "pub fn alpha() {}\n").unwrap();
    let mut cfg = RexConfig::default();
    cfg.workspace = dir.clone();
    let handle = Arc::new(IndexHandle::new(&dir));
    let (m1, m2) = dois_turnos(&cfg, handle);

    let json = serde_json::to_value(&m1).unwrap();
    for campo in ["index_parsed", "index_reused"] {
        assert!(json.get(campo).is_some(), "Metrics expoe `{campo}`: {json}");
    }
    assert_eq!(m1.index_parsed, 1);
    assert_eq!(m2.index_parsed, 0);
    assert_eq!(m2.index_reused, 1);
    let _ = std::fs::remove_dir_all(&dir);
}
