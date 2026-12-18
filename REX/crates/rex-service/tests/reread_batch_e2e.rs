//! Fim a fim da releitura pos-compactacao **dentro do `batch`** (F7.21, ADR-038).
//!
//! O que se prova: a ampliacao da faixa estigada (ADR-037) nao depende de a chamada
//! ser de topo. Quando o modelo pede a releitura dentro de um `batch`, o item tem os
//! `offset`/`limit` reescritos ali mesmo - ids, ordem e demais itens ficam intactos.
//! Item com `depends_on` **nao** e reescrito: ele pode ser lido depois de uma escrita
//! da mesma leva, e ampliar ali entregaria a versao antiga do arquivo.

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

/// Funcao que ocupa as linhas 1-12; a linha 11 tem o marcador que so chega ao modelo
/// se a faixa for ampliada (pedindo `limit=8` ele para antes dela).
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
    let dir = std::env::temp_dir().join(format!("rex_reread_batch_{nome}_{}", std::process::id()));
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

fn leitura(id: &str, path: &str, limit: u32) -> ToolCall {
    ToolCall {
        id: id.to_string(),
        name: "read_file".to_string(),
        args: serde_json::json!({"path": path, "limit": limit}),
    }
}

fn batch(id: &str, calls: serde_json::Value) -> ToolCall {
    ToolCall {
        id: id.to_string(),
        name: "batch".to_string(),
        args: serde_json::json!({ "calls": calls }),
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

/// Cinco leituras (a compactacao estiga as primeiras) e, na volta seguinte, a
/// releitura da faixa de `f0` **dentro de um batch**.
fn rodar(nome: &str, leva: serde_json::Value) -> (rex_agent::turn::Metrics, String) {
    let dir = workspace(nome, 5);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..5 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![leitura(&format!("c{i}"), &format!("src/f{i}.rs"), 8)],
        ));
    }
    script.push(ScriptedLlm::tool_turn("", vec![batch("b0", leva)]));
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
    let prompt = llm.ultimo_prompt();
    let _ = std::fs::remove_dir_all(&dir);
    (out.metrics, prompt)
}

/// 1) O `read_file` dentro do batch e reconhecido como releitura e sai ampliado.
#[test]
fn read_file_dentro_do_batch_vem_ampliado_ate_o_simbolo() {
    let leva = serde_json::json!([
        {"id": "a", "tool": "read_file", "args": {"path": "src/f0.rs", "limit": 8}},
        {"id": "b", "tool": "list_files", "args": {"path": "src"}}
    ]);
    let (m, prompt) = rodar("amplia", leva);

    assert!(
        m.compacted_results > 0,
        "a janela apertada tem de compactar: {m:?}"
    );
    assert_eq!(
        m.reread_resolved, 1,
        "o item do batch foi ampliado uma vez: {m:?}"
    );
    assert_eq!(m.reread_extra_lines, 4, "1-12 em vez de 1-8: {m:?}");
    assert_eq!(m.tool_blocked, 0, "resultado estigado nao bloqueia: {m:?}");
    assert!(
        prompt.contains("miolo_f0"),
        "a faixa ampliada entrega a linha 11 da funcao: {prompt}"
    );
    // O batch continua sendo um batch: os dois itens aparecem, na ordem pedida.
    assert!(prompt.contains("--- [0] read_file ---"), "{prompt}");
    assert!(prompt.contains("--- [1] list_files ---"), "{prompt}");
}

/// 2) Item com `depends_on` nao e reescrito: pode ser lido depois de uma escrita da
/// mesma leva, e a ampliacao entregaria o conteudo antigo.
#[test]
fn item_com_dependencia_no_batch_nao_e_ampliado() {
    let leva = serde_json::json!([
        {"id": "w", "tool": "write_file", "args": {"path": "src/novo.md", "content": "so nota\n"}},
        {"id": "r", "tool": "read_file", "args": {"path": "src/f0.rs", "limit": 8},
         "depends_on": ["w"]}
    ]);
    let (m, prompt) = rodar("depende", leva);

    assert!(m.compacted_results > 0, "{m:?}");
    assert_eq!(
        m.reread_resolved, 0,
        "item dependente fica com a faixa pedida: {m:?}"
    );
    assert_eq!(m.reread_extra_lines, 0, "{m:?}");
    assert!(
        !prompt.contains("miolo_f0"),
        "limit=8 nao alcanca a linha 11: {prompt}"
    );
}

/// 3) Faixa que ja cobre o simbolo inteiro nao e reescrita (o batch roda como veio).
#[test]
fn faixa_que_ja_cabe_no_simbolo_nao_e_reescrita_no_batch() {
    let leva = serde_json::json!([
        {"id": "a", "tool": "read_file", "args": {"path": "src/f0.rs", "limit": 12}}
    ]);
    let (m, prompt) = rodar("cabe", leva);

    assert!(m.compacted_results > 0, "{m:?}");
    assert_eq!(m.reread_resolved, 0, "nada a ampliar: {m:?}");
    assert!(
        prompt.contains("miolo_f0"),
        "a leitura de 12 linhas entrega tudo: {prompt}"
    );
}

/// 4) F7.25 (ADR-042): depender de uma LEITURA nao barra mais a ampliacao.
///
/// `list_files` nao muda o disco: o item que espera por ele le exatamente o que
/// leria sem a dependencia, entao a faixa do indice continua valendo.
#[test]
fn item_que_espera_leitura_ainda_e_ampliado() {
    let leva = serde_json::json!([
        {"id": "b", "tool": "list_files", "args": {"path": "src"}},
        {"id": "a", "tool": "read_file", "args": {"path": "src/f0.rs", "limit": 8},
         "depends_on": ["b"]}
    ]);
    let (m, prompt) = rodar("depende_leitura", leva);

    assert!(m.compacted_results > 0, "{m:?}");
    assert_eq!(
        m.reread_resolved, 1,
        "depender de leitura nao impede a ampliacao: {m:?}"
    );
    assert_eq!(m.reread_extra_lines, 4, "{m:?}");
    assert_eq!(m.tool_blocked, 0, "{m:?}");
    assert!(
        prompt.contains("miolo_f0"),
        "a faixa ampliada entrega a linha 11: {prompt}"
    );
}

/// 5) A dependencia que leva a uma ESCRITA (em qualquer nivel) continua barrando.
///
/// `r` espera por `m`, que espera por `w` (`write_file`): `r` roda depois da escrita
/// e a faixa do indice seria a de antes - ampliar entregaria conteudo velho com cara
/// de certo, que e pior que entregar a faixa pedida.
#[test]
fn dependencia_transitiva_de_escrita_continua_barrando() {
    let leva = serde_json::json!([
        {"id": "w", "tool": "write_file", "args": {"path": "src/novo.md", "content": "nota\n"}},
        {"id": "m", "tool": "list_files", "args": {"path": "src"}, "depends_on": ["w"]},
        {"id": "r", "tool": "read_file", "args": {"path": "src/f0.rs", "limit": 8},
         "depends_on": ["m"]}
    ]);
    let (m, prompt) = rodar("transitiva", leva);

    assert!(m.compacted_results > 0, "{m:?}");
    assert_eq!(
        m.reread_resolved, 0,
        "escrita no caminho das dependencias barra a ampliacao: {m:?}"
    );
    assert_eq!(m.reread_extra_lines, 0, "{m:?}");
    assert!(
        !prompt.contains("miolo_f0"),
        "limit=8 nao alcanca a linha 11: {prompt}"
    );
}
