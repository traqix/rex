//! Fim a fim da **faixa por arquivo em `read_files`** (F7.23, ADR-040).
//!
//! Antes: `paths` era só `["a.rs", "b.py"]` e um `limit` unico valia para todos — nao
//! havia como pedir "linhas 2-3 de a.rs e o b.py inteiro" numa chamada.
//!
//! Agora `paths` aceita string (herda o topo) **ou** objeto
//! `{"path", "offset", "limit"}` (faixa propria), e a traducao e **uma só**:
//! `rex_core::structure::read_keys`, a mesma que a ancora estrutural do stub usa.
//! Se as duas divergissem, o stub diria uma faixa e a leitura entregaria outra.

use std::cell::RefCell;
use std::path::PathBuf;
use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult, ToolCall};
use rex_index::IndexHandle;
use rex_llm::scripted::ScriptedLlm;
use rex_tools::registry::ToolContext;
use rex_tools::shell::FakeShell;

/// Modelo que grava o contexto exato de cada chamada (para ler o prompt de verdade).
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

/// Fonte com 7 linhas e marcas distintas por linha, para provar o que foi entregue.
fn fonte(nome: &str) -> String {
    format!(
        "pub fn inicio_{nome}() {{\n    let marca_dois_{nome} = 2;\n    let marca_tres_{nome} = 3;\n    let marca_quatro_{nome} = 4;\n}}\n\npub fn fim_{nome}() {{}}\n"
    )
}

fn workspace(nome: &str, n: usize) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_rfr_{nome}_{}", std::process::id()));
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

fn cfg(dir: &PathBuf) -> RexConfig {
    let mut cfg = RexConfig::default();
    cfg.workspace = dir.clone();
    cfg.web_enabled = false;
    cfg
}

fn cfg_apertada(dir: &PathBuf) -> RexConfig {
    let mut cfg = cfg(dir);
    cfg.tool_keep_full = 2;
    cfg.compaction_slack = 2;
    cfg
}

/// `paths` misto: o objeto leva a faixa dele, a string herda o `limit` do topo.
#[test]
fn read_files_honra_a_faixa_de_cada_arquivo() {
    let dir = workspace("faixa", 2);
    let cfg = cfg(&dir);

    let script = vec![
        ScriptedLlm::tool_turn(
            "",
            vec![ToolCall {
                id: "c1".to_string(),
                name: "read_files".to_string(),
                args: serde_json::json!({
                    "paths": [
                        {"path": "src/f0.rs", "offset": 2, "limit": 2},
                        "src/f1.rs"
                    ],
                    "limit": 5
                }),
            }],
        ),
        ScriptedLlm::answer("pronto"),
    ];

    let llm = Arc::new(RecordingLlm::new(script));
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(LlmClonado(llm.clone())), tools);
    let out = agent.run_turn("leia os dois").unwrap();

    assert_eq!(out.metrics.tool_calls, 1, "{:?}", out.metrics);
    let prompt = llm.ultimo_prompt();

    // f0: faixa propria 2-3 (a 4 nao entra).
    assert!(
        prompt.contains("marca_dois_f0") && prompt.contains("marca_tres_f0"),
        "as linhas 2-3 de f0 tem de vir: {prompt}"
    );
    assert!(
        !prompt.contains("marca_quatro_f0"),
        "a linha 4 de f0 ficou fora da faixa pedida: {prompt}"
    );
    // f1: string herda o `limit: 5` do topo - anda mais que a faixa do objeto.
    assert!(
        prompt.contains("marca_quatro_f1"),
        "f1 herda o limit do topo e passa da linha 3: {prompt}"
    );
    assert!(
        !prompt.contains("fim_f1"),
        "o limit 5 corta antes do fim do arquivo: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// A ancora estrutural do stub usa a **mesma** traducao de faixa: com a janela
/// apertada, o `read_files` estigado diz `linhas 1-2/7` (nao `1-fim` nem o 120 do
/// default), senao o stub mentiria sobre o que foi entregue.
#[test]
fn stub_estrutural_concorda_com_a_faixa_por_arquivo() {
    let dir = workspace("stub", 6);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..6 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![ToolCall {
                id: format!("c{i}"),
                name: "read_files".to_string(),
                args: serde_json::json!({
                    "paths": [{"path": format!("src/f{i}.rs"), "offset": 1, "limit": 2}]
                }),
            }],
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
    let out = agent.run_turn("leia as faixas").unwrap();

    assert!(
        out.metrics.compacted_results > 0,
        "a janela apertada tem de compactar: {:?}",
        out.metrics
    );
    assert!(
        out.metrics.compacted_structural > 0,
        "o stub tem de ganhar a linha estrutural: {:?}",
        out.metrics
    );

    let prompt = llm.ultimo_prompt();
    assert!(prompt.contains("resultado compactado"), "{prompt}");
    assert!(
        prompt.contains("estrutura: src/f0.rs linhas 1-2/7"),
        "o stub tem de dizer a faixa que o read_files realmente leu: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}
