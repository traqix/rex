//! Fim a fim do cache de ferramenta (F7.3, ADR-016).
//!
//! O que se prova: a mesma chamada com o mesmo argumento nao volta a tocar rede nem
//! disco; ordem de argumento diferente e a mesma chave; escrita invalida o cache; e o
//! o gate de cobertura continua guardando o que o cache nao pega (argumento diferente
//! com pagina inteira ja entregue -> bloqueio, nao re-download).

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::{FetchRequest, FetchResponse, Fetcher, LlmResponse, RexConfig, RexResult, ToolCall};
use rex_llm::scripted::ScriptedLlm;
use rex_tools::registry::ToolContext;
use rex_tools::shell::FakeShell;

/// Fetcher que sempre devolve a mesma pagina e conta as chamadas de rede.
struct CountingFetcher {
    calls: AtomicUsize,
    html: String,
}

impl Fetcher for CountingFetcher {
    fn fetch(&self, _req: &FetchRequest) -> RexResult<FetchResponse> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        Ok(FetchResponse {
            status: 200,
            body: self.html.clone().into_bytes(),
            content_type: "text/html; charset=utf-8".to_string(),
            final_url: String::new(),
            truncated: false,
        })
    }
}

/// Pagina com varios paragrafos: garante entrega **parcial** com `max_chars` pequeno
/// (e so entrega parcial passa pelo gate e chega ao cache).
fn pagina_grande() -> String {
    let mut html = String::from("<html><head><title>Doc</title></head><body>");
    for i in 1..=20 {
        html.push_str(&format!(
            "<p>paragrafo {i} com texto suficiente para ocupar espaco no orcamento de blocos</p>"
        ));
    }
    html.push_str("</body></html>");
    html
}

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_cache_{nome}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn call(id: &str, name: &str, args: serde_json::Value) -> ToolCall {
    ToolCall {
        id: id.to_string(),
        name: name.to_string(),
        args,
    }
}

fn agente(cfg: RexConfig, script: Vec<LlmResponse>, fetcher: Arc<dyn Fetcher>) -> Agent {
    let shell = Arc::new(FakeShell::ok("ok"));
    let tools = ToolContext::new(cfg.clone(), fetcher, shell);
    Agent::new(cfg, Box::new(ScriptedLlm::new(script)), tools)
}

#[test]
fn web_fetch_parcial_repetido_nao_baixa_duas_vezes() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("parcial");
    let fetcher = Arc::new(CountingFetcher {
        calls: AtomicUsize::new(0),
        html: pagina_grande(),
    });
    let args = serde_json::json!({"url": "https://example.com/doc", "max_chars": 120});
    let script = vec![
        ScriptedLlm::tool_turn("primeira", vec![call("c1", "web_fetch", args.clone())]),
        ScriptedLlm::tool_turn("segunda", vec![call("c2", "web_fetch", args.clone())]),
        ScriptedLlm::answer("fim"),
    ];
    let mut a = agente(cfg, script, fetcher.clone());
    let out = a.run_turn("baixe https://example.com/doc").unwrap();

    assert_eq!(
        out.metrics.tool_cache_hits, 1,
        "a 2a chamada identica tem de sair do cache: {:?}",
        out.metrics
    );
    assert_eq!(
        out.metrics.tool_blocked, 0,
        "entrega parcial nao e bloqueio: {:?}",
        out.metrics
    );
    assert_eq!(
        fetcher.calls.load(Ordering::SeqCst),
        1,
        "a rede so pode ser tocada uma vez"
    );
}

#[test]
fn ordem_dos_argumentos_nao_muda_a_chave() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("ordem");
    let fetcher = Arc::new(CountingFetcher {
        calls: AtomicUsize::new(0),
        html: pagina_grande(),
    });
    let a1 = serde_json::json!({"url": "https://example.com/doc", "max_chars": 120});
    let a2 = serde_json::json!({"max_chars": 120, "url": "https://example.com/doc"});
    let script = vec![
        ScriptedLlm::tool_turn("", vec![call("c1", "web_fetch", a1)]),
        ScriptedLlm::tool_turn("", vec![call("c2", "web_fetch", a2)]),
        ScriptedLlm::answer("fim"),
    ];
    let mut a = agente(cfg, script, fetcher.clone());
    let out = a.run_turn("baixe https://example.com/doc").unwrap();
    assert_eq!(
        out.metrics.tool_cache_hits, 1,
        "chave canonica: {:?}",
        out.metrics
    );
    assert_eq!(fetcher.calls.load(Ordering::SeqCst), 1);
}

#[test]
fn pagina_completa_repetida_vira_cache_hit_sem_rede() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("completa");
    let fetcher = Arc::new(CountingFetcher {
        calls: AtomicUsize::new(0),
        html: "<html><body><p>curta</p></body></html>".to_string(),
    });
    let args = serde_json::json!({"url": "https://example.com/curta"});
    let script = vec![
        ScriptedLlm::tool_turn("", vec![call("c1", "web_fetch", args.clone())]),
        ScriptedLlm::tool_turn("", vec![call("c2", "web_fetch", args)]),
        ScriptedLlm::answer("fim"),
    ];
    let mut a = agente(cfg, script, fetcher.clone());
    let out = a.run_turn("baixe https://example.com/curta").unwrap();
    assert_eq!(
        out.metrics.tool_cache_hits, 1,
        "chamada identica sai do cache: {:?}",
        out.metrics
    );
    assert_eq!(
        fetcher.calls.load(Ordering::SeqCst),
        1,
        "zero rede na repeticao"
    );
}

#[test]
fn argumento_diferente_nao_e_cache_e_ainda_cai_no_gate() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("gate");
    let fetcher = Arc::new(CountingFetcher {
        calls: AtomicUsize::new(0),
        html: "<html><body><p>curta</p></body></html>".to_string(),
    });
    let script = vec![
        ScriptedLlm::tool_turn(
            "",
            vec![call(
                "c1",
                "web_fetch",
                serde_json::json!({"url": "https://example.com/curta"}),
            )],
        ),
        ScriptedLlm::tool_turn(
            "",
            vec![call(
                "c2",
                "web_fetch",
                serde_json::json!({"url": "https://example.com/curta", "max_chars": 5000}),
            )],
        ),
        ScriptedLlm::answer("fim"),
    ];
    let mut a = agente(cfg, script, fetcher.clone());
    let out = a.run_turn("baixe https://example.com/curta").unwrap();
    assert_eq!(
        out.metrics.tool_cache_hits, 0,
        "argumento diferente nao casa a chave"
    );
    assert_eq!(
        out.metrics.tool_blocked, 1,
        "pagina inteira ja entregue: o gate de cobertura barra: {:?}",
        out.metrics
    );
    assert_eq!(fetcher.calls.load(Ordering::SeqCst), 1);
}

#[test]
fn escrita_invalida_o_cache() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("escrita");
    std::fs::write(cfg.workspace.join("a.txt"), "contem a agulha\n").unwrap();
    let fetcher = Arc::new(CountingFetcher {
        calls: AtomicUsize::new(0),
        html: pagina_grande(),
    });
    let busca = serde_json::json!({"pattern": "agulha"});
    let script = vec![
        ScriptedLlm::tool_turn(
            "",
            vec![
                call("c1", "search_text", busca.clone()),
                call(
                    "c2",
                    "write_file",
                    serde_json::json!({"path": "novo.txt", "content": "contem a agulha"}),
                ),
                call("c3", "search_text", busca),
            ],
        ),
        ScriptedLlm::answer("fim"),
    ];
    let mut a = agente(cfg, script, fetcher);
    let out = a.run_turn("crie novo.txt com a agulha").unwrap();
    assert_eq!(
        out.metrics.tool_cache_hits, 0,
        "escrita limpa o cache: a busca seguinte tem de rodar de novo: {:?}",
        out.metrics
    );
    assert_eq!(out.metrics.tool_calls, 3);
}

#[test]
fn busca_repetida_sem_acao_no_meio_e_hit() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("busca");
    std::fs::write(cfg.workspace.join("a.txt"), "contem a agulha\n").unwrap();
    let fetcher = Arc::new(CountingFetcher {
        calls: AtomicUsize::new(0),
        html: pagina_grande(),
    });
    let busca = serde_json::json!({"pattern": "agulha"});
    let script = vec![
        ScriptedLlm::tool_turn("", vec![call("c1", "search_text", busca.clone())]),
        ScriptedLlm::tool_turn("", vec![call("c2", "search_text", busca)]),
        ScriptedLlm::answer("fim"),
    ];
    let mut a = agente(cfg, script, fetcher);
    let out = a.run_turn("procure a agulha").unwrap();
    assert_eq!(
        out.metrics.tool_cache_hits, 1,
        "busca pura: {:?}",
        out.metrics
    );
    assert_eq!(out.metrics.tool_calls, 2);
}

#[test]
fn ferramenta_de_acao_nunca_e_cacheada() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("acao");
    let fetcher = Arc::new(CountingFetcher {
        calls: AtomicUsize::new(0),
        html: pagina_grande(),
    });
    let cmd = serde_json::json!({"command": "echo oi"});
    let script = vec![
        ScriptedLlm::tool_turn("", vec![call("c1", "run_command", cmd.clone())]),
        ScriptedLlm::tool_turn("", vec![call("c2", "run_command", cmd)]),
        ScriptedLlm::answer("fim"),
    ];
    let mut a = agente(cfg, script, fetcher);
    let out = a.run_turn("rode echo oi").unwrap();
    assert_eq!(
        out.metrics.tool_cache_hits, 0,
        "comando tem efeito colateral: {:?}",
        out.metrics
    );
    assert_eq!(out.metrics.tool_calls, 2);
}
