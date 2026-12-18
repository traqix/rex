//! Fim a fim da releitura pos-compactacao (F7.20, ADR-037).
//!
//! O que se prova: quando a compactacao estiga um resultado, o grant daquela faixa sai
//! com ele - a releitura e **atendida de novo** (nao bloqueada). O chassi, entao, usa o
//! indice para uma coisa so: se a faixa pedida **corta um simbolo**, a releitura sai com
//! a faixa ampliada ate o fim do simbolo. Uma volta entrega a funcao inteira em vez de
//! meia funcao. Zero LLM: a decisao sai do indice em memoria.

use std::cell::RefCell;
use std::path::PathBuf;
use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult, ToolCall};
use rex_index::IndexHandle;
use rex_llm::scripted::ScriptedLlm;
use rex_tools::registry::ToolContext;
use rex_tools::shell::FakeShell;

/// Gravador do contexto exato de cada chamada.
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

/// Funcao que ocupa as linhas 1-12: cabecalho, 10 linhas de corpo e o `}`.
///
/// A linha 11 tem um marcador exclusivo (`miolo_...`) que so chega ao modelo se a
/// faixa for ampliada: pedindo `limit=8` ele para antes dela.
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
    let dir = std::env::temp_dir().join(format!("rex_reread_{nome}_{}", std::process::id()));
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

/// Janela apertada: `keep_full = 2`, `slack = 2` -> o gatilho e 4 resultados.
fn cfg_apertada(dir: &PathBuf) -> RexConfig {
    let mut cfg = RexConfig::default();
    cfg.workspace = dir.clone();
    cfg.tool_keep_full = 2;
    cfg.compaction_slack = 2;
    cfg.web_enabled = false;
    cfg
}

/// 1) Cinco leituras (a compactacao estiga as tres primeiras), 2) releitura da faixa
/// estigada de `f0` com `limit=8` -> o indice amplia ate a linha 12.
///
/// Sao **cinco** e nao quatro: o gatilho da compactacao e `keep_full + slack` (4) e a
/// compactacao so age quando `live > trigger` — com quatro leituras nada teria sido
/// estigado ainda e a releitura seria atendida como pedida.
#[test]
fn releitura_de_faixa_estigada_vem_ampliada_ate_o_simbolo_inteiro() {
    let dir = workspace("amplia", 5);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..5 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("c{i}"), &format!("src/f{i}.rs"), 8)],
        ));
    }
    // A faixa 1-8 de f0 corta `longa_f0` (1-12) ao meio: a releitura tem de vir 1-12.
    script.push(ScriptedLlm::tool_turn("", vec![call("r0", "src/f0.rs", 8)]));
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

    assert!(
        m.compacted_results > 0,
        "a janela apertada tem de compactar: {m:?}"
    );
    assert_eq!(
        m.reread_resolved, 1,
        "a releitura foi ampliada uma vez: {m:?}"
    );
    // 1-12 em vez de 1-8: quatro linhas a mais (9, 10, 11, 12).
    assert_eq!(m.reread_extra_lines, 4, "linhas a mais entregues: {m:?}");
    assert_eq!(
        m.tool_blocked, 0,
        "resultado estigado nao bloqueia a releitura: {m:?}"
    );

    let prompt = llm.ultimo_prompt();
    assert!(
        prompt.contains("miolo_f0"),
        "a faixa ampliada tem de trazer a linha 11 da funcao: {prompt}"
    );
    assert!(
        prompt.contains("function longa_f0 (1-12)"),
        "o stub diz que o simbolo vai ate a linha 12: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// 2) Sem indice no turno nao ha o que ampliar: a releitura e atendida como pedida
/// (o caminho antigo continua valendo) e as metricas de releitura ficam zeradas.
#[test]
fn sem_indice_a_releitura_nao_e_ampliada() {
    let dir = workspace("sem_indice", 5);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..5 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("c{i}"), &format!("src/f{i}.rs"), 8)],
        ));
    }
    script.push(ScriptedLlm::tool_turn("", vec![call("r0", "src/f0.rs", 8)]));
    script.push(ScriptedLlm::answer("pronto"));

    let llm = Arc::new(RecordingLlm::new(script));
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        Arc::new(FakeShell::ok("ok")),
    );
    let mut agent = Agent::new(cfg, Box::new(LlmClonado(llm.clone())), tools);
    let out = agent.run_turn("leia os arquivos").unwrap();
    let m = out.metrics;

    assert!(m.compacted_results > 0, "{m:?}");
    assert_eq!(m.reread_resolved, 0, "sem indice nao ha ampliacao: {m:?}");
    assert_eq!(m.reread_extra_lines, 0, "{m:?}");
    let prompt = llm.ultimo_prompt();
    assert!(
        !prompt.contains("miolo_f0"),
        "a faixa pedida (limit=8) nao chega a linha 11: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

/// 3) Resultado **vivo** (nao estigado): a releitura da mesma faixa e do gate de
/// cobertura, como sempre foi - o chassi nao interfere.
#[test]
fn releitura_de_resultado_vivo_continua_sendo_bloqueada() {
    let dir = workspace("vivo", 1);
    let cfg = cfg_apertada(&dir);

    // `offset: 1` explicito na segunda chamada: argumento diferente do primeiro, entao
    // nao e cache hit (ADR-016) — quem responde e o gate de cobertura, que e o que
    // este teste quer provar.
    let mut segunda = call("r0", "src/f0.rs", 8);
    segunda.args = serde_json::json!({"path": "src/f0.rs", "offset": 1, "limit": 8});

    let script: Vec<LlmResponse> = vec![
        ScriptedLlm::tool_turn("", vec![call("c0", "src/f0.rs", 8)]),
        // Mesma faixa, ainda viva no contexto: LEITURA BLOQUEADA.
        ScriptedLlm::tool_turn("", vec![segunda]),
        ScriptedLlm::answer("pronto"),
    ];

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

    assert_eq!(m.compacted_results, 0, "nada foi compactado: {m:?}");
    assert_eq!(m.reread_resolved, 0, "resultado vivo nao e ampliado: {m:?}");
    assert_eq!(
        m.tool_blocked, 1,
        "quem decide aqui e o gate de cobertura: {m:?}"
    );
    let prompt = llm.ultimo_prompt();
    assert!(prompt.contains("LEITURA BLOQUEADA"), "{prompt}");

    let _ = std::fs::remove_dir_all(&dir);
}

/// 4) A faixa pedida ja cabe inteira no simbolo: nada a ampliar (`expand_range`
/// devolve `None`) e a chamada segue com os argumentos originais.
#[test]
fn faixa_que_ja_cabe_no_simbolo_nao_e_reescrita() {
    let dir = workspace("cabe", 5);
    let cfg = cfg_apertada(&dir);

    let mut script: Vec<LlmResponse> = Vec::new();
    for i in 0..5 {
        script.push(ScriptedLlm::tool_turn(
            "",
            vec![call(&format!("c{i}"), &format!("src/f{i}.rs"), 8)],
        ));
    }
    // limit=12 cobre a funcao inteira (1-12): nada a ampliar.
    script.push(ScriptedLlm::tool_turn(
        "",
        vec![call("r0", "src/f0.rs", 12)],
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

    assert!(m.compacted_results > 0, "{m:?}");
    assert_eq!(
        m.reread_resolved, 0,
        "faixa ja completa nao e reescrita: {m:?}"
    );
    let prompt = llm.ultimo_prompt();
    // O conteudo chega (a faixa foi atendida), so nao houve ampliacao.
    assert!(
        prompt.contains("miolo_f0"),
        "a leitura de 12 linhas entrega tudo: {prompt}"
    );

    let _ = std::fs::remove_dir_all(&dir);
}
