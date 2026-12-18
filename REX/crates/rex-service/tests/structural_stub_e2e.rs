//! Fim a fim da compactacao com **ancora estrutural** (F7.19, ADR-036).
//!
//! O que se prova: quando o resultado de um `read_file` e estigado, o stub passa a
//! carregar o que o **indice** conhece da faixa de linhas entregue - quais simbolos
//! existem ali e em que linhas. Assim a releitura pede `offset`/`limit` certo em vez
//! de reabrir o arquivo inteiro. Zero LLM: a linha sai do indice em memoria.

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

/// Fonte com dois simbolos bem separados: `inicio` (linhas 1-3) e `fim` (linhas 5-7).
fn fonte(nome: &str) -> String {
    format!(
        "pub fn inicio_{nome}() {{\n    let a = 1;\n}}\n\npub fn fim_{nome}() {{\n    let b = 2;\n}}\n"
    )
}

fn workspace(nome: &str, n: usize) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_struct_{nome}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    for i in 0..n {
        std::fs::write(
            dir.join("src").join(format!("f{i}.rs")),
            fonte(&format!("f{i}")),
        )
        .unwrap();
    }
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

/// 6 leituras com o indice vivo: os stubs tem de trazer `estrutura:` com os simbolos.
#[test]
fn stub_traz_a_estrutura_do_indice_para_a_faixa_lida() {
    let dir = workspace("faixa", 6);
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
    let metrics = out.metrics;

    assert!(
        metrics.compacted_results > 0,
        "a janela apertada tem de compactar: {metrics:?}"
    );
    assert!(
        metrics.compacted_structural > 0,
        "o stub tem de ganhar a linha estrutural: {metrics:?}"
    );

    let prompt = llm.ultimo_prompt();
    assert!(
        prompt.contains("resultado compactado"),
        "a ultima volta ve o stub: {prompt}"
    );
    assert!(
        prompt.contains("estrutura: src/f0.rs linhas 1-7/7"),
        "a faixa pedida (limit=30) e cortada no fim do arquivo: {prompt}"
    );
    // O simbolo da faixa lida aparece com nome e intervalo de linhas do indice.
    assert!(
        prompt.contains("function inicio_f0 (1-3)"),
        "os simbolos vem do indice: {prompt}"
    );
    assert!(
        prompt.contains("function fim_f0 (5-7)"),
        "os simbolos vem do indice: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// Sem indice no turno, o stub continua com as ancoras lexicais (ADR-021) e **nao**
/// inventa linha estrutural.
#[test]
fn sem_indice_o_stub_nao_tem_estrutura() {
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
    assert_eq!(
        out.metrics.compacted_structural, 0,
        "sem indice nao ha estrutura para ancorar: {:?}",
        out.metrics
    );
    let prompt = llm.ultimo_prompt();
    assert!(prompt.contains("resultado compactado"), "{prompt}");
    assert!(
        !prompt.contains("estrutura:"),
        "nao pode inventar estrutura: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// Arquivo criado **no meio** do turno (depois do `refresh()`): o indice em memoria nao
/// o conhece, entao o stub desse resultado fica sem linha estrutural - melhor nada que
/// linha errada.
#[test]
fn arquivo_criado_no_meio_do_turno_nao_ganha_estrutura_errada() {
    let dir = workspace("novo", 1);
    let cfg = cfg_apertada(&dir);

    // 1a volta: escreve `src/novo.rs` (acao, o indice nao e' atualizado no meio do turno).
    let mut script: Vec<LlmResponse> = vec![ScriptedLlm::tool_turn(
        "",
        vec![ToolCall {
            id: "w1".to_string(),
            name: "write_file".to_string(),
            args: serde_json::json!({"path": "src/novo.rs", "content": fonte("novo")}),
        }],
    )];
    // Depois, 6 leituras do arquivo novo: a primeira e' estigada mais tarde.
    for i in 0..6 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("r{i}"), "src/novo.rs", 30)],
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
    let out = agent.run_turn("crie e leia").unwrap();

    assert!(out.metrics.compacted_results > 0, "{:?}", out.metrics);
    let prompt = llm.ultimo_prompt();
    assert!(
        !prompt.contains("estrutura: src/novo.rs"),
        "arquivo fora do indice em memoria nao ganha estrutura: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// Wrapper para clonar o dublê dentro do `Agent` (que recebe `Box<dyn LlmClient>`).
struct LlmClonado(Arc<RecordingLlm>);

impl LlmClient for LlmClonado {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        self.0.complete(req)
    }
}
