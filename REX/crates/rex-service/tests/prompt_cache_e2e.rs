//! Fim a fim da metrica de cache de prompt (F8.1, ADR-044).
//!
//! O que se prova: o `cached_tokens` que o provedor reporta chega ao `Metrics` do
//! turno somado por chamada, sem se confundir com `prompt_tokens`; e um provedor
//! que **nao** reporta cache (campo ausente) zera a metrica em vez de inventar
//! numero. Sem isso nao ha como saber se o prefixo do prompt esta' batendo no
//! cache do provedor — era exatamente o ponto cego do REX.

use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult, ToolCall, Usage};
use rex_llm::scripted::ScriptedLlm;
use rex_tools::registry::ToolContext;
use rex_tools::shell::FakeShell;

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_pcache_{nome}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

/// Cliente que devolve as respostas do roteiro, mas com o `usage` que o teste
/// manda — e' a unica forma de simular um provedor que reporta cache.
struct CachingLlm {
    inner: ScriptedLlm,
    cached: Vec<u64>,
    calls: std::cell::Cell<usize>,
}

impl LlmClient for CachingLlm {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        let n = self.calls.get();
        self.calls.set(n + 1);
        let mut resp = self.inner.complete(req)?;
        resp.usage = Usage {
            prompt_tokens: 1000,
            completion_tokens: 10,
            cached_tokens: self.cached.get(n).copied().unwrap_or(0),
        };
        Ok(resp)
    }
}

fn agente(cfg: RexConfig, script: Vec<LlmResponse>, cached: Vec<u64>) -> Agent {
    let shell = Arc::new(FakeShell::ok("ok"));
    let tools = ToolContext::new(cfg.clone(), rex_web::default_fetcher(), shell);
    let llm = CachingLlm {
        inner: ScriptedLlm::new(script),
        cached,
        calls: std::cell::Cell::new(0),
    };
    Agent::new(cfg, Box::new(llm), tools)
}

fn call(id: &str, name: &str, args: serde_json::Value) -> ToolCall {
    ToolCall {
        id: id.to_string(),
        name: name.to_string(),
        args,
    }
}

#[test]
fn cache_do_provedor_soma_por_chamada_e_nao_se_mistura_com_o_prompt() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("soma");
    std::fs::write(cfg.workspace.join("a.txt"), "contem a agulha\n").unwrap();
    let script = vec![
        ScriptedLlm::tool_turn(
            "",
            vec![call("c1", "search_text", serde_json::json!({"pattern": "agulha"}))],
        ),
        ScriptedLlm::answer("fim"),
    ];
    // 1a volta: 900 dos 1000 tokens vieram do cache; 2a volta (a resposta): 950.
    let mut a = agente(cfg, script, vec![900, 950]);
    let out = a.run_turn("procure a agulha").unwrap();

    assert_eq!(out.metrics.model_calls, 2, "duas voltas ao modelo");
    assert_eq!(
        out.metrics.prompt_tokens, 2000,
        "o prompt continua contando os tokens cheios: {:?}",
        out.metrics
    );
    assert_eq!(
        out.metrics.prompt_cache_hits, 1850,
        "o cache e' a soma do que o provedor serviu do cache: {:?}",
        out.metrics
    );
}

#[test]
fn provedor_sem_cache_reportado_zera_a_metrica() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("zero");
    let script = vec![ScriptedLlm::answer("pronto")];
    // O roteiro devolve `cached_tokens: 0`; o cliente sobrescreve com 0 tambem:
    // e' o caso de um provedor que simplesmente nao tem cache de prefixo.
    let mut a = agente(cfg, script, vec![0]);
    let out = a.run_turn("oi").unwrap();
    assert_eq!(
        out.metrics.prompt_cache_hits, 0,
        "sem cache do provedor a metrica e' zero, nunca um numero inventado: {:?}",
        out.metrics
    );
}

#[test]
fn cache_maior_que_o_prompt_fica_limitado_ao_prompt() {
    // Um provedor que reporte mais tokens em cache do que o proprio prompt e'
    // inconsistente; o medidor nao pode propagar esse numero para o total.
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("clamp");
    let script = vec![ScriptedLlm::answer("pronto")];
    let mut a = agente(cfg, script, vec![5000]);
    let out = a.run_turn("oi").unwrap();
    assert!(
        out.metrics.prompt_cache_hits <= out.metrics.prompt_tokens,
        "cache nao pode passar do prompt: cache={} prompt={}",
        out.metrics.prompt_cache_hits,
        out.metrics.prompt_tokens
    );
}
