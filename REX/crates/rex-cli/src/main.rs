//! `rex` - o binario do chassi.
//!
//! Subcomandos:
//! ```text
//! rex selftest                     turno completo com ScriptedLlm (offline, sem rede)
//! rex index   [--root DIR] [--outline NOME]
//! rex plan    "pedido" [--root DIR]  antecipacao deterministica (sem LLM)
//! rex web     URL [--max-chars N] [--focus T]
//! rex turn    "pedido" [--root DIR]  turno real (precisa de REX_API_KEY)
//! rex doctor  [--root DIR] [--json]  diagnostico de ambiente (sem rede, sem LLM)
//! ```
//!
//! Regra: subcomando nunca entra em `panic` por erro de entrada - imprime e sai != 0.

use std::path::PathBuf;
use std::sync::Arc;

use rex_agent::{Agent, Anticipation};
use rex_core::{LlmClient, RexConfig, ToolCall};
use rex_index::Index;
use rex_llm::{OpenRouterClient, ScriptedLlm};
use rex_tools::{FakeShell, StdShell, ToolContext};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let code = run(&args);
    std::process::exit(code);
}

fn run(args: &[String]) -> i32 {
    let Some(cmd) = args.first().map(|s| s.as_str()) else {
        print_help();
        return 0;
    };
    let rest = &args[1..];
    match cmd {
        "selftest" => cmd_selftest(),
        "index" => cmd_index(rest),
        "plan" => cmd_plan(rest),
        "web" => cmd_web(rest),
        "turn" => cmd_turn(rest),
        "sessions" => cmd_sessions(rest),
        "doctor" => cmd_doctor(rest),
        "team" => cmd_team(rest),
        "version" | "--version" | "-V" => {
            println!("{}", version_line());
            0
        }
        "help" | "--help" | "-h" => {
            print_help();
            0
        }
        other => {
            eprintln!("subcomando desconhecido: {other}");
            print_help();
            2
        }
    }
}

/// Versao de UMA fonte: `CARGO_PKG_VERSION` do workspace (`REX/Cargo.toml`).
/// O teste de contrato (`tests/version_contract.rs`) exige que app e CLI batam.
fn version_line() -> String {
    format!(
        "rex {} ({} {})",
        env!("CARGO_PKG_VERSION"),
        std::env::consts::OS,
        std::env::consts::ARCH
    )
}

/// Texto de ajuda. Separado de `print_help` para ser testavel.
fn help_text() -> String {
    format!(
        "{}\n\n\
         chassi de harness code (Rust)\n\n\
         uso:\n  \
          rex selftest                          turno offline com ScriptedLlm\n  \
          rex index   [--root DIR] [--watch]    indice incremental (+ vigia)\n  \
          rex index   --outline ARQ             simbolos de um arquivo\n  \
          rex index   --refs NOME               quem referencia\n  \
          rex index   --impact NOME [--depth N] o que quebra\n  \
          rex plan    \"pedido\" [--root DIR]     antecipacao deterministica (sem LLM)\n  \
          rex web     URL [--max-chars N] [--focus TERMO]\n  \
          rex turn    \"pedido\" [--session ID|new]   turno real (precisa de REX_API_KEY)\n  \
          rex sessions [--show ID] [--resume ID]\n  \
          rex doctor  [--root DIR] [--json]      diagnostico de ambiente (sem rede)\n  \
          rex team    \"pedido\" [--root DIR] [--rounds N] [--roles a,b]  equipe de papeis\n  \
          rex version | --version | -V\n  \
          rex help | --help | -h\n\n\
         codigos de saida: 0 ok · 1 falha do pedido · 2 uso errado",
        version_line()
    )
}

fn print_help() {
    println!("{}", help_text());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ajuda_traz_versao_e_todos_os_subcomandos() {
        let h = help_text();
        assert!(h.starts_with(&format!("rex {}", env!("CARGO_PKG_VERSION"))));
        for cmd in [
            "selftest", "index", "plan", "web", "turn", "sessions", "team", "doctor", "version",
        ] {
            assert!(h.contains(cmd), "ajuda sem o subcomando {cmd}");
        }
    }

    #[test]
    fn roles_da_cli_sao_lidos_como_lista() {
        let a = |s: &str| vec![s.to_string()];
        assert_eq!(
            roles_of(&a("--roles=dev,revisor")),
            Some(vec!["dev".into(), "revisor".into()])
        );
        // Espaco e vazio sao tolerados: `--roles " dev , , revisor "`.
        let espaco = vec!["--roles".to_string(), " dev , , revisor ".to_string()];
        assert_eq!(
            roles_of(&espaco),
            Some(vec!["dev".into(), "revisor".into()]),
            "espaco e item vazio nao viram papel"
        );
        // Sem a flag: equipe padrao (None), nao lista vazia.
        assert_eq!(roles_of(&a("--rounds=3")), None);
        // A validacao de nome desconhecido e a do `roster_specs`, usada pela CLI e
        // pela janela: aqui so se prova que a flag chega nela como lista.
        assert!(rex_service::TurnService::roster_specs(Some(&["nao_existe".to_string()])).is_err());
    }

    #[test]
    fn versao_traz_versao_do_crate_e_plataforma() {
        let v = version_line();
        assert!(v.starts_with(&format!("rex {}", env!("CARGO_PKG_VERSION"))));
        assert!(v.contains(std::env::consts::OS));
    }

    #[test]
    fn versao_e_help_saem_com_zero() {
        assert_eq!(run(&["--version".to_string()]), 0);
        assert_eq!(run(&["version".to_string()]), 0);
        assert_eq!(run(&["--help".to_string()]), 0);
        assert_eq!(run(&["nao-existe".to_string()]), 2);
    }
}

/// Valor de uma flag (`--root X` ou `--root=X`).
fn flag(args: &[String], name: &str) -> Option<String> {
    let mut it = args.iter().peekable();
    while let Some(a) = it.next() {
        if a == name {
            return it.peek().map(|v| v.to_string());
        }
        if let Some(v) = a.strip_prefix(&format!("{name}=")) {
            return Some(v.to_string());
        }
    }
    None
}

/// Primeiro argumento que nao e flag nem valor de flag.
fn positional(args: &[String]) -> Option<String> {
    let mut skip = false;
    for a in args {
        if skip {
            skip = false;
            continue;
        }
        if a.starts_with("--") {
            skip = !a.contains('=');
            continue;
        }
        return Some(a.clone());
    }
    None
}

/// `--roles a,b` -> lista de nomes; `None` = a flag nao veio (equipe padrao).
///
/// Separado de `cmd_team` para ser testavel: a CLI passa a mesma lista que a janela
/// passa, e a validacao de verdade (nome desconhecido = erro) e a do `roster_specs`.
fn roles_of(args: &[String]) -> Option<Vec<String>> {
    flag(args, "--roles").map(|v| {
        v.split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect()
    })
}

fn config(args: &[String]) -> RexConfig {
    let mut cfg = RexConfig::default().with_env();
    if let Some(root) = flag(args, "--root") {
        cfg.workspace = PathBuf::from(root);
    }
    cfg
}

fn cmd_index(args: &[String]) -> i32 {
    let cfg = config(args);
    let handle = std::sync::Arc::new(rex_index::IndexHandle::new(&cfg.workspace));
    let delta = handle.refresh();
    println!(
        "{} arquivos, {} fontes ({} com AST), {} simbolos · {} relidos, {} reaproveitados (raiz {})",
        handle.stats().files,
        handle.stats().source_files,
        handle.stats().ast_files,
        handle.stats().symbols,
        delta.parsed,
        delta.reused,
        cfg.workspace.display()
    );
    if args.iter().any(|a| a == "--watch") {
        let watcher = handle.start_watch(1_500);
        println!(
            "vigia ligado (motor {}); Ctrl+C para sair",
            watcher.engine().as_str()
        );
        loop {
            if watcher.check() {
                let d = handle.last_delta();
                println!(
                    "geracao {}: {} relidos, {} reusados, {} removidos · {} simbolos",
                    handle.generation(),
                    d.parsed,
                    d.reused,
                    d.removed,
                    handle.stats().symbols
                );
            }
            std::thread::sleep(std::time::Duration::from_millis(200));
        }
    }
    let index = handle.snapshot();
    let wanted = flag(args, "--outline").or_else(|| {
        if args.iter().any(|a| a == "--outline") {
            None
        } else {
            None
        }
    });
    if let Some(path) = wanted {
        match index.file(&path) {
            Some(file) => {
                println!("\nOUTLINE {path} ({} linhas)", file.lines);
                // O papel de cada simbolo (ADR-039/043) sai do grafo e e escrito pelo
                // MESMO formatador do stub da compactacao (`rex_core::role_text`): aqui
                // para todos os simbolos do arquivo de uma vez. Duas copias divergiriam.
                let graph = rex_index::RefGraph::build(&index);
                for sym in &file.symbols {
                    let (chama, usado) = graph.role(&sym.name);
                    let (callees, callers) = graph.role_names(&sym.name);
                    let partes: Vec<String> = [
                        rex_core::structure::role_text("chama", chama, &callees),
                        rex_core::structure::role_text("usado por", usado, &callers),
                    ]
                    .into_iter()
                    .filter(|p| !p.is_empty())
                    .collect();
                    let papel = if partes.is_empty() {
                        String::new()
                    } else {
                        format!("  {}", partes.join(", "))
                    };
                    println!(
                        "  {:>5}-{:<5} {:?} {}{}",
                        sym.line, sym.end_line, sym.kind, sym.name, papel
                    );
                }
            }
            None => {
                eprintln!("arquivo nao indexado: {path}");
                return 1;
            }
        }
    }

    // Grafo de referencias (ADR-020): quem usa quem.
    let graph_wanted = flag(args, "--refs").or_else(|| flag(args, "--impact"));
    if let Some(name) = graph_wanted {
        let graph = rex_index::RefGraph::build(&index);
        if args.iter().any(|a| a == "--impact") {
            let depth = flag(args, "--depth")
                .and_then(|v| v.parse::<usize>().ok())
                .unwrap_or(rex_index::refs::DEFAULT_IMPACT_DEPTH);
            let imp = graph.impact(&name, depth);
            if imp.files.is_empty() {
                println!("impacto de {name}: nenhum arquivo afetado (ate {depth} salto(s))");
                return 0;
            }
            println!(
                "impacto de {name}: {} arquivo(s), {} simbolo(s), ate {} salto(s)",
                imp.files.len(),
                imp.symbols.len(),
                imp.max_depth
            );
            for f in &imp.files {
                println!("  - {} (nivel {})", f.path, f.depth);
            }
            if !imp.symbols.is_empty() {
                println!("  simbolos: {}", imp.symbols.join(", "));
            }
        } else {
            let sites = graph.referencers(&name);
            if sites.is_empty() {
                println!("{name}: nenhuma referencia (ou nao e simbolo indexado)");
                return 0;
            }
            println!("{name}: {} referencia(s)", sites.len());
            for s in &sites {
                println!(
                    "  {}:{} {}",
                    s.path,
                    s.line,
                    if s.call { "(chamada)" } else { "(acesso)" }
                );
            }
            let callees = graph.callees(&name);
            if !callees.is_empty() {
                println!("  chama: {}", callees.join(", "));
            }
        }
    }
    0
}

fn cmd_plan(args: &[String]) -> i32 {
    let cfg = config(args);
    let Some(query) = positional(args) else {
        eprintln!("uso: rex plan \"pedido\" [--root DIR]");
        return 2;
    };
    let index = Index::build(&cfg.workspace).unwrap_or_default();
    let ant = rex_agent::anticipate(&index, &cfg, &query);
    println!(
        "antecipacao: {} chars, {} arquivos, {} urls",
        ant.chars,
        ant.files.len(),
        ant.web_urls.len()
    );
    println!("{}", ant.text);
    0
}

fn cmd_web(args: &[String]) -> i32 {
    let cfg = config(args);
    let Some(url) = positional(args) else {
        eprintln!("uso: rex web URL [--max-chars N] [--focus TERMO]");
        return 2;
    };
    let max_chars = flag(args, "--max-chars")
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(cfg.web_default_chars);
    let focus = flag(args, "--focus");
    let valid = match rex_web::validate_url(&url, cfg.allow_private_hosts) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("url recusada: {url} - {e}");
            return 1;
        }
    };
    let fetcher = rex_web::default_fetcher();
    let req = rex_core::FetchRequest {
        url: valid.clone(),
        timeout_ms: cfg.web_timeout_ms,
        max_bytes: cfg.web_max_bytes,
    };
    let resp = match fetcher.fetch(&req) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("falha ao baixar {url}: {e}");
            return 1;
        }
    };
    let html = rex_web::charset::decode(&resp.body, &resp.content_type);
    let base = if resp.final_url.is_empty() {
        valid
    } else {
        resp.final_url
    };
    let doc = rex_web::extract(&html, &base);
    let blocks = rex_web::to_blocks(&doc.text);
    let sel = rex_web::select(&blocks, max_chars, focus.as_deref());
    println!("{}", rex_web::format_for_llm(&doc.title, &sel, max_chars));
    0
}

/// Turno offline: antecipacao real + modelo roteirizado (3 voltas, 0 rede).
fn cmd_selftest() -> i32 {
    let cfg = RexConfig::default();
    let warning = std::sync::Arc::new(rex_tools::FakeShell::ok("1 passed"));
    let tools = ToolContext::new(cfg.clone(), rex_web::default_fetcher(), warning);
    let root = cfg.workspace.clone();

    // Roteiro: le o arquivo pedido, roda um comando, responde.
    let script = vec![
        ScriptedLlm::tool_turn(
            "vou ler o arquivo",
            vec![ToolCall {
                id: "c1".into(),
                name: "read_file".into(),
                args: serde_json::json!({"path": "Cargo.toml"}),
            }],
        ),
        ScriptedLlm::tool_turn(
            "e rodar o teste",
            vec![ToolCall {
                id: "c2".into(),
                name: "run_command".into(),
                args: serde_json::json!({"command": "cargo test"}),
            }],
        ),
        ScriptedLlm::answer("turno concluido"),
    ];
    let llm = ScriptedLlm::new(script);
    let prompt_sizes = {
        // O dublê é consumido dentro do Agent; medimos pelo próprio resultado.
        Vec::<usize>::new()
    };
    let _ = prompt_sizes;

    let sess = rex_session::Session::create(&root, &root.display().to_string(), "selftest");
    println!("sessao: {}", sess.id());
    let mut agent = Agent::new(cfg, Box::new(llm), tools).with_session(sess);
    let outcome = match agent.run_turn("leia Cargo.toml e rode os testes") {
        Ok(o) => o,
        Err(e) => {
            eprintln!("selftest falhou: {e}");
            return 1;
        }
    };
    println!("parada: {:?}", outcome.stop);
    println!("resposta: {}", outcome.answer);
    println!(
        "metricas: {}",
        serde_json::to_string(&outcome.metrics).unwrap_or_default()
    );
    if outcome.stop != rex_budget::StopReason::Completed {
        eprintln!("selftest: esperava Completed, veio {:?}", outcome.stop);
        return 1;
    }
    println!("selftest ok (raiz {})", root.display());
    0
}

fn cmd_turn(args: &[String]) -> i32 {
    let cfg = config(args);
    let Some(query) = positional(args) else {
        eprintln!("uso: rex turn \"pedido\" [--root DIR] [--session ID|new]");
        return 2;
    };
    let client: Box<dyn LlmClient> = Box::new(OpenRouterClient::from_env());
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        rex_tools::default_shell(&cfg),
    );
    let mut agent = Agent::new(cfg.clone(), client, tools);

    // Historico (ADR-024): `--session new` abre uma nova; `--session ID` retoma; sem flag,
    // continua a sessao mais recente do workspace (ou cria a primeira).
    let session = match flag(args, "--session").as_deref() {
        Some("new") => Some(rex_session::Session::create(
            &cfg.workspace,
            &cfg.workspace.display().to_string(),
            &cfg.model,
        )),
        Some(id) => Some(rex_session::Session::open(
            &cfg.workspace,
            id,
            &cfg.workspace.display().to_string(),
            &cfg.model,
        )),
        None => {
            let id = rex_session::latest(&cfg.workspace).unwrap_or_else(rex_session::new_id);
            Some(rex_session::Session::open(
                &cfg.workspace,
                &id,
                &cfg.workspace.display().to_string(),
                &cfg.model,
            ))
        }
    };
    let sid = session.as_ref().map(|s| s.id().to_string());
    if let Some(id) = &sid {
        eprintln!("sessao={id}");
    }
    if let Some(s) = session {
        agent = agent.with_session(s);
    }
    match agent.run_turn(&query) {
        Ok(outcome) => {
            println!("{}", outcome.answer);
            eprintln!(
                "parada={:?} voltas={} chamadas={} tokens={}+{}",
                outcome.stop,
                outcome.metrics.rounds,
                outcome.metrics.model_calls,
                outcome.metrics.prompt_tokens,
                outcome.metrics.completion_tokens
            );
            0
        }
        Err(e) => {
            eprintln!("turno falhou: {e}");
            1
        }
    }
}

/// `rex team` - equipe de papeis conversando pelo canal (ADR-027).
fn cmd_team(args: &[String]) -> i32 {
    let cfg = config(args);
    let Some(task) = positional(args) else {
        eprintln!("uso: rex team \"pedido\" [--root DIR] [--rounds N] [--roles a,b]");
        return 2;
    };
    let model = cfg.model.clone();
    let llm: Arc<dyn rex_team::LlmFactory> = Arc::new(move |_name: &str| -> Box<dyn LlmClient> {
        Box::new(OpenRouterClient::from_env())
    });
    let tools = ToolContext::new(
        cfg.clone(),
        rex_web::default_fetcher(),
        rex_tools::default_shell(&cfg),
    );
    // `--roles` (ADR-043): a mesma validacao que a janela usa (`roster_specs`),
    // para a CLI nao aceitar papel que a UI recusaria.
    let roles = roles_of(args);
    let specs = match rex_service::TurnService::roster_specs(roles.as_deref()) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("equipe recusada: {e}");
            return 2;
        }
    };
    let mut team = match rex_team::Team::new(cfg.clone(), specs, llm, tools) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("equipe recusada: {e}");
            return 2;
        }
    };
    if let Some(rounds) = flag(args, "--rounds").and_then(|v| v.parse::<usize>().ok()) {
        team = team.with_max_rounds(Some(rounds));
    }
    let res = match team.run(&task) {
        Ok(r) => r,
        Err(e) => {
            eprintln!("equipe falhou: {e}");
            return 1;
        }
    };
    println!("{}", res.transcript());
    for (name, answer) in &res.answers {
        println!("\n[{name}] {answer}");
    }
    eprintln!(
        "parada={} rodadas={} turnos={} chamadas={} tokens={}+{} (modelo {model})",
        res.stopped_reason,
        res.rounds,
        res.turns,
        res.tool_calls,
        res.prompt_tokens,
        res.completion_tokens
    );
    if res.completed() {
        0
    } else {
        1
    }
}

/// `rex sessions` - lista, mostra ou imprime a retomada de uma sessao (ADR-024).
fn cmd_sessions(args: &[String]) -> i32 {
    let cfg = config(args);
    let root = &cfg.workspace;
    if let Some(id) = flag(args, "--show") {
        let path = rex_session::Session::path_of(root, &id);
        if !path.exists() {
            eprintln!("sessao nao encontrada: {id}");
            return 1;
        }
        for line in rex_session::read(&path) {
            match line {
                rex_session::Line::Turn { n, .. } => println!("--- turno {n} ---"),
                rex_session::Line::User { text } => println!("  pedido: {text}"),
                rex_session::Line::Tool {
                    round,
                    name,
                    target,
                    chars,
                    blocked,
                    action,
                } => println!(
                    "  [volta {round}] {name}{} {chars} chars{}{}",
                    target.map(|t| format!(" -> {t}")).unwrap_or_default(),
                    if blocked { " (bloqueada)" } else { "" },
                    if action { " (acao)" } else { "" }
                ),
                rex_session::Line::Answer { text } => println!("  resposta: {text}"),
                rex_session::Line::Stop {
                    reason,
                    rounds,
                    tokens,
                } => {
                    println!("  parada: {reason} · {rounds} volta(s) · {tokens} tokens")
                }
                rex_session::Line::Header {
                    version,
                    id,
                    workspace,
                    model,
                    ..
                } => println!("cabecalho v{version} id={id} workspace={workspace} modelo={model}"),
            }
        }
        return 0;
    }
    if let Some(id) = flag(args, "--resume") {
        let path = rex_session::Session::path_of(root, &id);
        let text =
            rex_session::resume_text(&path, cfg.session_resume_turns, cfg.session_resume_chars);
        if text.is_empty() {
            println!("{id}: nada para retomar (sem turno fechado)");
            return 0;
        }
        println!("{text}");
        return 0;
    }
    let list = rex_session::list(root);
    if list.is_empty() {
        println!(
            "nenhuma sessao em {}",
            rex_session::Session::dir(root).display()
        );
        return 0;
    }
    for s in &list {
        println!(
            "{} · {} turno(s) · {} bytes · {} · {}",
            s.id, s.turns, s.bytes, s.last_stop, s.last_query
        );
    }
    0
}

/// `rex doctor` - diagnostico de ambiente sem rede e sem LLM (ADR-034).
///
/// Sai 0 sempre: o relatorio e o produto; quem decide o que fazer e quem le.
/// `--json` imprime a mesma coisa em JSON (para `jq`/dashboard).
fn cmd_doctor(args: &[String]) -> i32 {
    let cfg = config(args);
    let doc = rex_service::diagnose(&cfg);
    if args.iter().any(|a| a == "--json") {
        println!("{}", serde_json::to_string_pretty(&doc).unwrap_or_default());
        return 0;
    }
    println!("{}", doc.render().trim_end());
    println!(
        "\n{} falha(s), {} aviso(s) · {}",
        doc.fails,
        doc.warns,
        if doc.healthy {
            "saudavel"
        } else {
            "pede atencao"
        }
    );
    0
}

/// Nao usado em producao: mantido para o compilador nao reclamar de import.
#[allow(dead_code)]
fn _keep_shell_types() -> (Arc<dyn rex_core::ShellRunner>, Anticipation) {
    (Arc::new(StdShell), Anticipation::default())
}

#[allow(dead_code)]
fn _keep(fake: FakeShell) -> FakeShell {
    fake
}
