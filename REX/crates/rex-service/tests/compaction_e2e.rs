//! Fim a fim da compactacao por resumo (F7.8, ADR-021).
//!
//! O que se prova: quando a janela estoura, o texto inteiro sai do historico mas a
//! **pista** sobrevive no stub - o nome da chamada com seus argumentos e as linhas
//! ancora (erro de compilador, `arquivo:linha`, `exit=`). Zero LLM: regra lexical.

use std::cell::RefCell;
use std::path::PathBuf;
use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult, ToolCall};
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

    /// Todo o texto que foi para o modelo na ultima chamada (system + mensagens).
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

fn workspace(nome: &str, arquivos: &[(&str, &str)]) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_comp_{nome}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    for (nome, corpo) in arquivos {
        std::fs::write(dir.join("src").join(nome), corpo).unwrap();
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

/// Configura a janela apertada: com `keep_full = 2` e `slack = 2` o gatilho e 4.
fn cfg_apertada(dir: &PathBuf) -> RexConfig {
    let mut cfg = RexConfig::default();
    cfg.workspace = dir.clone();
    cfg.tool_keep_full = 2;
    cfg.compaction_slack = 2;
    cfg.web_enabled = false;
    cfg
}

/// 6 fontes, cada uma com 30 linhas e uma linha de erro no meio (ancora garantida).
fn fontes(n: usize) -> Vec<(String, String)> {
    (0..n)
        .map(|i| {
            let mut corpo = String::new();
            for l in 1..=30 {
                if l == 15 {
                    corpo.push_str(&format!("error[E0425]: nao encontrado (caso {i})\n"));
                } else {
                    corpo.push_str(&format!("let v{l}_{i} = {l}; // linha de enchimento\n"));
                }
            }
            (format!("f{i}.rs"), corpo)
        })
        .collect()
}

#[test]
fn stub_carrega_ancora_da_compilacao_e_o_resumo_da_chamada() {
    let fontes = fontes(6);
    let pares: Vec<(&str, &str)> = fontes
        .iter()
        .map(|(n, c)| (n.as_str(), c.as_str()))
        .collect();
    let dir = workspace("ancora", &pares);
    let cfg = cfg_apertada(&dir);

    // 6 voltas lendo um arquivo cada, depois a resposta final.
    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..6 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("c{i}"), &format!("src/f{i}.rs"), 30)],
        ));
    }
    script.push(ScriptedLlm::answer("pronto"));

    let llm = RecordingLlm::new(script);
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(llm), tools);
    let out = agent.run_turn("leia os arquivos").unwrap();
    let metrics = out.metrics;

    assert!(
        metrics.compacted_results > 0,
        "a janela apertada tem de compactar: {metrics:?}"
    );
    assert!(
        metrics.compacted_anchors > 0,
        "as linhas-ancora tem de sobreviver no stub: {metrics:?}"
    );
    // 6 resultados vivos, keep_full=2, slack=2 -> gatilho 4: sobram 2 vivos.
    assert_eq!(
        metrics.tool_blocked, 0,
        "nenhuma leitura foi bloqueada: {metrics:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn o_prompt_que_vai_ao_modelo_tem_o_stub_e_nao_o_texto() {
    let fontes = fontes(6);
    let pares: Vec<(&str, &str)> = fontes
        .iter()
        .map(|(n, c)| (n.as_str(), c.as_str()))
        .collect();
    let dir = workspace("stub", &pares);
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
    agent.run_turn("leia os arquivos").unwrap();

    let prompt = llm.ultimo_prompt();
    assert!(
        prompt.contains("resultado compactado"),
        "a ultima volta ve o stub: {prompt}"
    );
    assert!(
        prompt.contains("error[E0425]"),
        "a ancora (erro de compilador) tem de chegar ao modelo: {prompt}"
    );
    // O resumo da chamada sai em ordem canonica de chave (BTreeMap): `limit` antes de `path`.
    assert!(
        prompt.contains("read_file(limit=30, path=\"src/f"),
        "o stub tem de dizer qual chamada o produziu: {prompt}"
    );
    assert!(
        prompt.contains("Chame a mesma ferramenta com os mesmos argumentos"),
        "o stub precisa ensinar como recuperar o texto inteiro: {prompt}"
    );
    // O texto integral do PRIMEIRO arquivo (o estigado) nao esta mais no contexto: so a
    // ancora sobrevive. `let v3_0` identifica f0; `let v3_5` (f5, ainda viva) continua.
    assert!(
        !prompt.contains("let v3_0 = 3;"),
        "o corpo inteiro do resultado estigado nao pode continuar no contexto"
    );
    assert!(
        prompt.contains("let v3_5 = 3;"),
        "os resultados ainda vivos seguem inteiros no contexto"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

/// Envelopa um `Arc<RecordingLlm>` para entregar ao `Agent` (`Box<dyn LlmClient>`).
struct LlmClonado(Arc<RecordingLlm>);

impl LlmClient for LlmClonado {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        self.0.complete(req)
    }
}

#[test]
fn rea_leitura_depois_de_compactar_volta_a_ser_permitida() {
    // Estigar tira o resultado do contexto -> o grant sai com ele -> reler e legitimo.
    let fontes = fontes(6);
    let pares: Vec<(&str, &str)> = fontes
        .iter()
        .map(|(n, c)| (n.as_str(), c.as_str()))
        .collect();
    let dir = workspace("reler", &pares);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..6 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("c{i}"), &format!("src/f{i}.rs"), 30)],
        ));
    }
    // f0 foi estigado: pedir de novo tem de ser atendido, nao bloqueado.
    script.push(ScriptedLlm::tool_turn(
        "",
        vec![call("relê", "src/f0.rs", 5)],
    ));
    script.push(ScriptedLlm::answer("pronto"));

    let llm = Arc::new(RecordingLlm::new(script));
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(LlmClonado(llm.clone())), tools);
    let out = agent.run_turn("leia os arquivos").unwrap();

    assert_eq!(
        out.metrics.tool_blocked, 0,
        "reler o que foi estigado e permitido: {:?}",
        out.metrics
    );
    assert_eq!(
        out.metrics.tool_calls, 7,
        "7 chamadas atendidas: {:?}",
        out.metrics
    );
    let _ = std::fs::remove_dir_all(&dir);
}
