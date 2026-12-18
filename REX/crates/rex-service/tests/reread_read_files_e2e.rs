//! Fim a fim da releitura agrupada pos-compactacao (F7.24, ADR-041).
//!
//! `read_files` entrega varios arquivos numa chamada. Depois que a compactacao estiga
//! o resultado, reler os mesmos `paths` com o mesmo `limit` e reconhecido **pela
//! chamada inteira** (chave canonica) e cada entrada de `paths` e ampliada no lugar
//! dela, ate o fim do simbolo que o indice conhece ali. Zero LLM: a decisao sai dos
//! argumentos e do indice em memoria.

use std::cell::RefCell;
use std::path::PathBuf;
use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult, ToolCall};
use rex_index::IndexHandle;
use rex_llm::scripted::ScriptedLlm;
use rex_tools::registry::ToolContext;
use rex_tools::shell::FakeShell;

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

struct LlmClonado(Arc<RecordingLlm>);

impl LlmClient for LlmClonado {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        self.0.complete(req)
    }
}

/// Funcao que ocupa as linhas 1-12; a linha 11 tem marcador exclusivo.
fn fonte(nome: &str) -> String {
    let mut s = format!("pub fn longa_{nome}() {{\n");
    for n in 2..=10 {
        s.push_str(&format!("    let passo_{n} = {n};\n"));
    }
    s.push_str(&format!("    let miolo_{nome} = 11;\n"));
    s.push_str("}\n");
    s
}

fn workspace(nome: &str, n: usize) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_reread_rf_{nome}_{}", std::process::id()));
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

fn chamada_rf(id: &str, paths: &[String], limit: u32) -> ToolCall {
    ToolCall {
        id: id.to_string(),
        name: "read_files".to_string(),
        args: serde_json::json!({"paths": paths, "limit": limit}),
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

/// 1) Cinco `read_files` com `limit: 8` (a compactacao estiga os primeiros), depois a
/// releitura da mesma chamada de `f0` -> o indice amplia cada entrada ate a linha 12.
#[test]
fn read_files_estigado_vem_ampliado_por_entrada() {
    let dir = workspace("amplia", 5);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..5 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![chamada_rf(&format!("c{i}"), &[format!("src/f{i}.rs")], 8)],
        ));
    }
    // Mesma chamada de `c0`: a faixa estigada 1-8 corta `longa_f0` (1-12).
    script.push(ScriptedLlm::tool_turn(
        "",
        vec![chamada_rf("r0", &["src/f0.rs".to_string()], 8)],
    ));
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
    let m = out.metrics;

    assert!(m.compacted_results > 0, "a janela apertada compacta: {m:?}");
    assert_eq!(m.reread_resolved, 1, "uma entrada ampliada: {m:?}");
    assert_eq!(m.reread_extra_lines, 4, "1-12 em vez de 1-8: {m:?}");
    assert_eq!(m.tool_blocked, 0, "resultado estigado nao bloqueia: {m:?}");

    let prompt = llm.ultimo_prompt();
    assert!(
        prompt.contains("miolo_f0"),
        "a faixa ampliada traz a linha 11 da funcao: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// 2) Duas entradas na mesma chamada: cada uma ganha a **sua** faixa ampliada.
#[test]
fn duas_entradas_sao_ampliadas_cada_uma_na_sua_faixa() {
    let dir = workspace("duas", 9);
    let cfg = cfg_apertada(&dir);

    let dois = vec!["src/f4.rs".to_string(), "src/f5.rs".to_string()];
    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..4 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![chamada_rf(&format!("c{i}"), &[format!("src/f{i}.rs")], 8)],
        ));
    }
    // Leitura agrupada de dois arquivos novos (`d0`), ainda com `limit: 8`.
    script.push(ScriptedLlm::tool_turn("", vec![chamada_rf("d0", &dois, 8)]));
    // Mais tres leituras para que `d0` seja estigado pela compactacao.
    for i in 6..9 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![chamada_rf(&format!("c{i}"), &[format!("src/f{i}.rs")], 8)],
        ));
    }
    // Releitura identica da chamada `d0` (mesmos paths, mesmo limit).
    script.push(ScriptedLlm::tool_turn("", vec![chamada_rf("r0", &dois, 8)]));
    script.push(ScriptedLlm::answer("pronto"));

    let llm = Arc::new(RecordingLlm::new(script));
    let handle = Arc::new(IndexHandle::new(&dir));
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(LlmClonado(llm.clone())), tools).with_index(handle);
    let out = agent.run_turn("leia os dois").unwrap();
    let m = out.metrics;

    assert!(m.compacted_results > 0, "{m:?}");
    assert_eq!(m.reread_resolved, 2, "duas entradas ampliadas: {m:?}");
    assert_eq!(m.reread_extra_lines, 8, "4 linhas por entrada: {m:?}");

    let prompt = llm.ultimo_prompt();
    assert!(
        prompt.contains("miolo_f4"),
        "a primeira entrada traz a linha 11 de f4: {prompt}"
    );
    assert!(
        prompt.contains("miolo_f5"),
        "a segunda entrada traz a linha 11 de f5: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// 3) `read_files` que **nao** repete a chamada estigada (limit diferente) e leitura
/// nova: nada e ampliado e o gate de cobertura decide como sempre.
#[test]
fn read_files_com_limit_diferente_nao_e_releitura() {
    let dir = workspace("outro", 5);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..5 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![chamada_rf(&format!("c{i}"), &[format!("src/f{i}.rs")], 8)],
        ));
    }
    // Mesmo arquivo, `limit` diferente: argumento diferente => leitura nova.
    script.push(ScriptedLlm::tool_turn(
        "",
        vec![chamada_rf("r0", &["src/f0.rs".to_string()], 6)],
    ));
    script.push(ScriptedLlm::answer("pronto"));

    let llm = Arc::new(RecordingLlm::new(script));
    let handle = Arc::new(IndexHandle::new(&dir));
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(LlmClonado(llm.clone())), tools).with_index(handle);
    let out = agent.run_turn("leia").unwrap();
    let m = out.metrics;

    assert!(m.compacted_results > 0, "{m:?}");
    assert_eq!(
        m.reread_resolved, 0,
        "argumento diferente nao amplia: {m:?}"
    );
    assert_eq!(m.reread_extra_lines, 0, "{m:?}");

    let _ = std::fs::remove_dir_all(&dir);
}
