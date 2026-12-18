//! Fim a fim da compactacao com **papel do simbolo** (F7.22, ADR-039).
//!
//! O que se prova: quando um `read_file` vira stub, a linha estrutural nao diz so
//! "function retry_after (12-30)" - diz tambem o *papel* daquele simbolo no grafo de
//! referencias: quantos simbolos do projeto ele chama e por quantos sites e usado.
//! Quem le o resumo sabe se esta olhando uma folha ou um hub **antes** de reabrir.
//!
//! Zero LLM: o papel sai do `RefGraph` em memoria (ADR-020), nao de heuristica no texto.

use std::cell::RefCell;
use std::path::PathBuf;
use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult, ToolCall};
use rex_index::IndexHandle;
use rex_llm::scripted::ScriptedLlm;
use rex_tools::registry::ToolContext;
use rex_tools::shell::FakeShell;

/// Modelo que grava o contexto exato de cada chamada, para inspecionar os stubs.
struct RecordingLlm {
    script: RefCell<Vec<LlmResponse>>,
    prompts: RefCell<Vec<String>>,
}

impl RecordingLlm {
    fn new(script: Vec<LlmResponse>) -> Self {
        Self {
            script: RefCell::new(script),
            prompts: RefCell::new(Vec::new()),
        }
    }

    fn ultimo_prompt(&self) -> String {
        self.prompts.borrow().last().cloned().unwrap_or_default()
    }
}

impl LlmClient for RecordingLlm {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        let mut todo = String::new();
        for m in &req.messages {
            todo.push_str(&m.content);
            todo.push('\n');
        }
        self.prompts.borrow_mut().push(todo);
        let mut script = self.script.borrow_mut();
        if script.is_empty() {
            return Ok(ScriptedLlm::answer("fim"));
        }
        Ok(script.remove(0))
    }
}

/// Wrapper para clonar o dublê dentro do `Agent` (que recebe `Box<dyn LlmClient>`).
struct LlmClonado(Arc<RecordingLlm>);

impl LlmClient for LlmClonado {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        self.0.complete(req)
    }
}

/// `src/f{i}.rs`: `folha` (nao chama ninguem do projeto) e `hub` (chama `folha`,
/// e e usada por `src/usuario.rs`). A faixa pedida cobre os dois.
fn fonte(i: usize) -> String {
    format!(
        "pub fn folha_{i}() {{\n    let a = 1;\n}}\n\npub fn hub_{i}() {{\n    folha_{i}();\n}}\n"
    )
}

fn usuario(n: usize) -> String {
    let mut out = String::new();
    for i in 0..n {
        out.push_str(&format!("pub fn usa_{i}() {{ hub_{i}(); }}\n"));
    }
    out
}

fn workspace(nome: &str, n: usize) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_role_{nome}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    for i in 0..n {
        std::fs::write(dir.join("src").join(format!("f{i}.rs")), fonte(i)).unwrap();
    }
    // Um unico arquivo que usa todos os `hub_*`: cada hub ganha um chamador de fora.
    std::fs::write(dir.join("src/usuario.rs"), usuario(n)).unwrap();
    dir
}

fn call(id: &str, path: &str, limit: u32) -> ToolCall {
    ToolCall {
        id: id.to_string(),
        name: "read_file".to_string(),
        args: serde_json::json!({"path": path, "limit": limit}),
    }
}

fn cfg_apertada(dir: &PathBuf) -> RexConfig {
    let mut cfg = RexConfig::default();
    cfg.workspace = dir.clone();
    cfg.tool_keep_full = 2;
    cfg.compaction_slack = 2;
    cfg.web_enabled = false;
    cfg
}

/// O stub diz o papel: `hub` chama 1 e e usado por 1; `folha` nao chama ninguem
/// e e usada por `hub`.
#[test]
fn stub_diz_o_papel_do_simbolo_no_grafo() {
    let dir = workspace("papel", 6);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..6 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("c{i}"), &format!("src/f{i}.rs"), 30)],
        ));
    }
    script.push(ScriptedLlm::answer("pronto"));

    let llm = Arc::new(RecordingLlm::new(script));
    let handle = Arc::new(IndexHandle::new(&dir));
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(LlmClonado(llm.clone())), tools).with_index(handle);
    let out = agent.run_turn("leia os arquivos").unwrap();

    assert!(out.metrics.compacted_structural > 0, "{:?}", out.metrics);
    let prompt = llm.ultimo_prompt();
    // O hub chama folha e e chamado por `usa_*` (outro arquivo):
    assert!(
        prompt.contains("function hub_0 (5-7) chama folha_0, usado por usa_0"),
        "o papel vem do grafo, com nome quando e um so: {prompt}"
    );
    // A folha nao chama ninguem do projeto: so o lado de "usado por" aparece.
    assert!(
        prompt.contains("function folha_0 (1-3) usado por hub_0"),
        "folha nao tem 'chama': {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// Sem indice no turno o stub nao tem estrutura nem papel - nao inventa grafo.
#[test]
fn sem_indice_nao_ha_papel_nem_estrutura() {
    let dir = workspace("sem", 6);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..6 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("c{i}"), &format!("src/f{i}.rs"), 30)],
        ));
    }
    script.push(ScriptedLlm::answer("pronto"));

    let llm = Arc::new(RecordingLlm::new(script));
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(LlmClonado(llm.clone())), tools);
    let out = agent.run_turn("leia os arquivos").unwrap();

    assert!(out.metrics.compacted_results > 0, "{:?}", out.metrics);
    assert_eq!(out.metrics.compacted_structural, 0, "{:?}", out.metrics);
    let prompt = llm.ultimo_prompt();
    assert!(!prompt.contains("estrutura:"), "{prompt}");
    assert!(
        !prompt.contains("usado por"),
        "sem grafo nao ha papel: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// Simbolo sem chamada conhecida (o arquivo e indexado, mas ninguem o referencia):
/// a linha estrutural aparece e **nao** ganha parentese de papel.
#[test]
fn simbolo_sem_uso_nao_ganha_parentese() {
    let dir = workspace("isolado", 6);
    // Remove o usuario: nenhum hub passa a ser usado de fora.
    std::fs::remove_file(dir.join("src/usuario.rs")).unwrap();
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..6 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("c{i}"), &format!("src/f{i}.rs"), 30)],
        ));
    }
    script.push(ScriptedLlm::answer("pronto"));

    let llm = Arc::new(RecordingLlm::new(script));
    let handle = Arc::new(IndexHandle::new(&dir));
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(LlmClonado(llm.clone())), tools).with_index(handle);
    let out = agent.run_turn("leia os arquivos").unwrap();

    assert!(out.metrics.compacted_structural > 0, "{:?}", out.metrics);
    let prompt = llm.ultimo_prompt();
    assert!(
        prompt.contains("function hub_0 (5-7) chama folha_0"),
        "hub chama folha mas nao e usado: {prompt}"
    );
    // `folha_0` continua usada por `hub_0` (o "usado por" dela e legitimo); quem nao
    // pode ganhar o lado de "usado por" e o `hub_0`, que perdeu o unico usuario.
    assert!(
        !prompt.contains("chama folha_0, usado por"),
        "ninguem usa hub_0 de fora: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}
