//! F8.2 (ADR-046): o cache de ferramenta **atravessa turnos** e obedece a versao do
//! disco.
//!
//! Antes: `ToolCache` vivia dentro de `run_loop` e o `Agent` nascia a cada turno, entao
//! o turno 2 relia do disco tudo o que o turno 1 ja tinha lido (o mesmo `read_file` do
//! mesmo arquivo, byte a byte igual). Agora o `TurnService` guarda o cache e o entrega
//! ao agente de cada turno.
//!
//! O que se prova aqui, pelo caminho real (`TurnService::run_turn`):
//! 1. `read_file` do mesmo arquivo em dois turnos = **hit** (nao volta ao disco);
//! 2. arquivo alterado no meio = **miss** (a versao `(mtime, size)` muda);
//! 3. `list_files` da raiz em dois turnos = **hit**;
//! 4. `write_file` no turno 1 invalida o que aquele caminho alimentava no turno 2.
//!
//! NOTA sobre a consulta: o pedido NAO cita o nome do arquivo. Se citasse, a antecipacao
//! (ADR-019) entregaria o arquivo no prompt e o gate de cobertura (ADR-005) bloquearia o
//! `read_file` — bloqueio nao entra no cache, e o teste mediria o gate, nao o cache.

use std::sync::Arc;

use rex_core::{LlmResponse, RexConfig, ToolCall};
use rex_llm::scripted::ScriptedLlm;
use rex_service::{LlmSource, TurnService};
use rex_tools::FakeShell;

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_x_{nome}_{}", std::process::id()));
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

/// Um `LlmSource` que devolve um script por turno (o servico cria o cliente a cada turno).
fn source(turnos: Vec<Vec<LlmResponse>>) -> Arc<dyn LlmSource> {
    let turnos = Arc::new(std::sync::Mutex::new(Some(turnos)));
    Arc::new(move || -> Box<dyn rex_core::LlmClient> {
        let script = turnos
            .lock()
            .unwrap()
            .as_mut()
            .and_then(|t| if t.is_empty() { None } else { Some(t.remove(0)) })
            .unwrap_or_default();
        Box::new(ScriptedLlm::new(script))
    })
}

fn servico(cfg: RexConfig, turnos: Vec<Vec<LlmResponse>>) -> TurnService {
    TurnService::new(cfg, source(turnos), Arc::new(FakeShell::ok("ok")))
}

#[test]
fn read_file_do_mesmo_arquivo_em_dois_turnos_e_cache_hit() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("hit");
    std::fs::write(cfg.workspace.join("a.rs"), "pub fn hello() {}\n").unwrap();

    let ler = call("c1", "read_file", serde_json::json!({"path": "a.rs"}));
    let svc = servico(
        cfg,
        vec![
            vec![
                ScriptedLlm::tool_turn("", vec![ler.clone()]),
                ScriptedLlm::answer("turno 1"),
            ],
            vec![
                ScriptedLlm::tool_turn("", vec![call("c2", "read_file", serde_json::json!({"path": "a.rs"}))]),
                ScriptedLlm::answer("turno 2"),
            ],
        ],
    );

    let r1 = svc.run_turn("mostre o arquivo principal", |_| {}).expect("turno 1");
    assert_eq!(r1.metrics.tool_cache_hits, 0, "{:?}", r1.metrics);

    let r2 = svc.run_turn("mostre o arquivo principal", |_| {}).expect("turno 2");
    assert_eq!(
        r2.metrics.tool_cache_hits, 1,
        "o turno 2 tem de reaproveitar o read_file do turno 1: {:?}",
        r2.metrics
    );
    assert_eq!(r2.metrics.tool_calls, 1, "a chamada aconteceu (do cache)");
}

#[test]
fn arquivo_alterado_no_meio_derruba_o_cache() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("mudou");
    let alvo = cfg.workspace.join("a.rs");
    std::fs::write(&alvo, "pub fn hello() {}\n").unwrap();

    let svc = servico(
        cfg,
        vec![
            vec![
                ScriptedLlm::tool_turn("", vec![call("c1", "read_file", serde_json::json!({"path": "a.rs"}))]),
                ScriptedLlm::answer("turno 1"),
            ],
            vec![
                ScriptedLlm::tool_turn("", vec![call("c2", "read_file", serde_json::json!({"path": "a.rs"}))]),
                ScriptedLlm::answer("turno 2"),
            ],
        ],
    );

    svc.run_turn("mostre o arquivo principal", |_| {}).expect("turno 1");
    // Conteudo diferente e' o que importa: `(mtime, size)` muda (o tamanho ja muda).
    std::fs::write(&alvo, "pub fn hello() {}\npub fn outro() {}\n").unwrap();

    let r2 = svc.run_turn("mostre o arquivo principal", |_| {}).expect("turno 2");
    assert_eq!(
        r2.metrics.tool_cache_hits, 0,
        "arquivo mudou: o cache tem de ser miss: {:?}",
        r2.metrics
    );
}

#[test]
fn list_files_da_raiz_em_dois_turnos_e_cache_hit() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("lista");
    std::fs::write(cfg.workspace.join("a.rs"), "pub fn hello() {}\n").unwrap();

    let svc = servico(
        cfg,
        vec![
            vec![
                ScriptedLlm::tool_turn("", vec![call("c1", "list_files", serde_json::json!({"path": "."}))]),
                ScriptedLlm::answer("turno 1"),
            ],
            vec![
                ScriptedLlm::tool_turn("", vec![call("c2", "list_files", serde_json::json!({"path": "."}))]),
                ScriptedLlm::answer("turno 2"),
            ],
        ],
    );

    let _ = svc.run_turn("liste", |_| {}).expect("turno 1");
    let r2 = svc.run_turn("liste de novo", |_| {}).expect("turno 2");
    assert_eq!(
        r2.metrics.tool_cache_hits, 1,
        "listagem igual: {:?}",
        r2.metrics
    );
}

#[test]
fn escrita_no_turno_anterior_invalida_o_caminho_no_turno_seguinte() {
    let mut cfg = RexConfig::default();
    cfg.workspace = workspace("escreve");
    std::fs::write(cfg.workspace.join("a.txt"), "contem a agulha\n").unwrap();

    let busca = serde_json::json!({"pattern": "agulha"});
    let svc = servico(
        cfg,
        vec![
            vec![
                ScriptedLlm::tool_turn(
                    "",
                    vec![
                        call("c1", "read_file", serde_json::json!({"path": "a.txt"})),
                        // Escreve no MESMO caminho: o resultado lido acima fica velho.
                        call(
                            "c2",
                            "write_file",
                            serde_json::json!({"path": "a.txt", "content": "sem nada\n"}),
                        ),
                    ],
                ),
                ScriptedLlm::answer("turno 1"),
            ],
            vec![
                ScriptedLlm::tool_turn("", vec![call("c3", "read_file", serde_json::json!({"path": "a.txt"}))]),
                ScriptedLlm::answer("turno 2"),
            ],
            vec![
                ScriptedLlm::tool_turn("", vec![call("c4", "search_text", busca)]),
                ScriptedLlm::answer("turno 3"),
            ],
        ],
    );

    let _ = svc.run_turn("leia e grave", |_| {}).expect("turno 1");
    let r2 = svc.run_turn("leia de novo", |_| {}).expect("turno 2");
    assert_eq!(
        r2.metrics.tool_cache_hits, 0,
        "o caminho foi escrito: a leitura seguinte nao pode vir do cache: {:?}",
        r2.metrics
    );
    // A memoria do servico estava limpa para o novo conteudo.
    let r3 = svc.run_turn("procure a agulha", |_| {}).expect("turno 3");
    assert_eq!(r3.metrics.tool_calls, 1, "a busca rodou: {:?}", r3.metrics);
}
