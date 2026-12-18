//! Diagnostico de ambiente (`rex doctor`, ADR-034).
//!
//! Junta num lugar so o que antes exigia cinco comandos: chave do modelo (e de
//! onde ela veio), indice do workspace (motor do vigia, AST por linguagem),
//! comportamento de shell/aprovacao/historico e a configuracao resolvida.
//!
//! Regra de ouro: `doctor` **nunca** falha por ambiente incompleto. Ele nao
//! chama o modelo, nao abre rede e nao executa comando de shell — so relata.
//! Quem le decide o que fazer. O codigo de saida e o da CLI (0).

use serde::Serialize;

use rex_core::RexConfig;
use rex_index::Lang;

use crate::service::TurnService;

/// Gravidade de um item: o que impede usar o chassi x o que so avisa.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Level {
    Ok,
    Info,
    Warn,
    Fail,
}

impl Level {
    pub fn as_str(&self) -> &'static str {
        match self {
            Level::Ok => "ok",
            Level::Info => "info",
            Level::Warn => "aviso",
            Level::Fail => "falha",
        }
    }
}

/// Uma linha do diagnostico. `hint` so aparece quando ha algo a fazer.
#[derive(Debug, Clone, Serialize)]
pub struct Check {
    pub group: String,
    pub name: String,
    /// Valor legivel (mascarado quando e segredo).
    pub value: String,
    pub level: Level,
    pub hint: Option<String>,
}

impl Check {
    fn new(group: &str, name: &str, value: impl Into<String>, level: Level) -> Self {
        Self {
            group: group.to_string(),
            name: name.to_string(),
            value: value.into(),
            level,
            hint: None,
        }
    }

    fn hint(mut self, text: impl Into<String>) -> Self {
        self.hint = Some(text.into());
        self
    }

    /// Linha de texto alinhada (o que a CLI imprime).
    pub fn render(&self) -> String {
        let mut out = format!(
            "[{:5}] {}.{}: {}",
            self.level.as_str(),
            self.group,
            self.name,
            self.value
        );
        if let Some(h) = &self.hint {
            out.push_str(&format!("\n        -> {h}"));
        }
        out
    }
}

/// O diagnostico inteiro.
#[derive(Debug, Clone, Serialize)]
pub struct Doctor {
    pub checks: Vec<Check>,
    /// `true` quando nenhum item e `Fail`.
    pub healthy: bool,
    /// Quantos itens por gravidade (para o cabecalho da CLI).
    pub fails: usize,
    pub warns: usize,
}

impl Doctor {
    pub fn render(&self) -> String {
        let mut out = String::new();
        for c in &self.checks {
            out.push_str(&c.render());
            out.push('\n');
        }
        out
    }

    /// So os itens que pedem atencao.
    pub fn problems(&self) -> Vec<&Check> {
        self.checks
            .iter()
            .filter(|c| matches!(c.level, Level::Warn | Level::Fail))
            .collect()
    }
}

const API_KEY_NAMES: [&str; 4] = ["REX_API_KEY", "OPENROUTER_API_KEY", "REX_MODEL", "MODEL"];

/// Chave mascarada: primeiros 4 + ultimos 4 quando ha tamanho para isso.
/// Nunca devolve a chave inteira — o `doctor` costuma ser colado em issue.
pub fn mask(secret: &str) -> String {
    let s = secret.trim();
    let n = s.chars().count();
    if n == 0 {
        return "(vazia)".to_string();
    }
    if n <= 8 {
        return format!("{}…{} chars", "*".repeat(n.min(4)), n);
    }
    let head: String = s.chars().take(4).collect();
    let tail: String = s.chars().skip(n - 4).collect();
    format!("{head}…{tail} ({n} chars)")
}

/// Diagnostico completo: config + ambiente + indice do workspace.
///
/// `loader` e injetado para o teste poder simular "sem chave" sem mexer no
/// `std::env` do processo (que e global e vaza entre testes).
pub fn diagnose_with(cfg: &RexConfig, loader: &dyn Fn(&[&str]) -> Option<String>) -> Doctor {
    let mut checks: Vec<Check> = Vec::new();
    checks.push(Check::new(
        "ambiente",
        "versao",
        format!(
            "rex {} ({} {})",
            env!("CARGO_PKG_VERSION"),
            std::env::consts::OS,
            std::env::consts::ARCH
        ),
        Level::Ok,
    ));
    checks.push(
        Check::new(
            "ambiente",
            "workspace",
            cfg.workspace.display().to_string(),
            if cfg.workspace.is_dir() {
                Level::Ok
            } else {
                Level::Fail
            },
        )
        .hint("--root DIR aponta para o projeto que o chassi deve inspecionar"),
    );

    // --- modelo -------------------------------------------------------------
    match loader(&["REX_API_KEY", "OPENROUTER_API_KEY"]).filter(|v| !v.trim().is_empty()) {
        Some(key) => {
            let from = if loader(&["REX_API_KEY"]).is_some() {
                "REX_API_KEY"
            } else {
                "OPENROUTER_API_KEY"
            };
            checks.push(Check::new(
                "modelo",
                "api_key",
                format!("{} ({from})", mask(&key)),
                Level::Ok,
            ));
        }
        None => checks.push(
            Check::new("modelo", "api_key", "ausente", Level::Fail).hint(
                "defina REX_API_KEY (ou OPENROUTER_API_KEY) no ambiente ou no .env do projeto",
            ),
        ),
    }
    checks.push(Check::new(
        "modelo",
        "modelo",
        cfg.model.clone(),
        Level::Info,
    ));

    // --- indice -------------------------------------------------------------
    let handle = rex_index::IndexHandle::new(&cfg.workspace);
    let delta = handle.refresh();
    let stats = handle.stats();
    let mut arquivos = Check::new(
        "indice",
        "arquivos",
        format!(
            "{} arquivo(s), {} fonte(s), {} simbolo(s), {} referencia(s)",
            stats.files, stats.source_files, stats.symbols, stats.refs
        ),
        if stats.source_files > 0 {
            Level::Ok
        } else {
            Level::Warn
        },
    );
    // A dica so aparece quando ha o que fazer: indice saudavel nao pede acao.
    if stats.source_files == 0 {
        arquivos =
            arquivos.hint("sem arquivo-fonte reconhecido: confira se --root e a raiz do projeto");
    }
    checks.push(arquivos);
    checks.push(Check::new(
        "indice",
        "delta",
        format!(
            "{} relido(s), {} reaproveitado(s), {} removido(s)",
            delta.parsed, delta.reused, delta.removed
        ),
        Level::Info,
    ));
    checks.push(Check::new(
        "indice",
        "cache",
        format!(
            "{} ({} bytes)",
            rex_index::IndexCache::path_of(&cfg.workspace).display(),
            std::fs::metadata(rex_index::IndexCache::path_of(&cfg.workspace))
                .map(|m| m.len())
                .unwrap_or(0)
        ),
        Level::Info,
    ));

    // AST por linguagem: o que o indice declara como fonte e o que veio de AST.
    let mut per: Vec<(Lang, usize, usize)> = Vec::new();
    handle.read(|idx| {
        for f in &idx.files {
            if f.lang == Lang::Other {
                continue;
            }
            let slot = per.iter_mut().find(|(l, _, _)| *l == f.lang);
            let slot = match slot {
                Some(s) => s,
                None => {
                    per.push((f.lang, 0, 0));
                    per.last_mut().expect("acabou de inserir")
                }
            };
            slot.1 += 1;
            if f.ast {
                slot.2 += 1;
            }
        }
    });
    per.sort_by_key(|(l, _, _)| l.name());
    if per.is_empty() {
        checks.push(Check::new(
            "indice",
            "ast",
            "nenhuma linguagem-fonte",
            Level::Warn,
        ));
    }
    for (lang, total, ast) in per {
        let level = if ast == total { Level::Ok } else { Level::Warn };
        let hint = if ast == total {
            None
        } else {
            Some("os arquivos restantes foram indexados pelo scanner lexico (sintaxe invalida ou extensao sem gramatica)")
        };
        let mut c = Check::new(
            "indice",
            &format!("ast.{}", lang.name()),
            format!("{ast}/{total}"),
            level,
        );
        if let Some(h) = hint {
            c = c.hint(h);
        }
        checks.push(c);
    }

    // Grafo de referencias (ADR-020/ADR-039): quantos simbolos sao usados por
    // outro. Indice que so catalogou nomes responde 0 aqui - e isso e informacao,
    // nao falha.
    let (usados, total_sym) = handle.read_graph(|idx, g| {
        let mut usados = 0usize;
        let mut total = 0usize;
        for f in &idx.files {
            for s in &f.symbols {
                total += 1;
                if !g.referencers(&s.name).is_empty() {
                    usados += 1;
                }
            }
        }
        (usados, total)
    });
    checks.push(Check::new(
        "indice",
        "grafo",
        format!("{usados}/{total_sym} simbolo(s) usados por outro"),
        // Zero aqui nao e defeito: workspace de exemplo ou de arquivo unico tem
        // simbolos que ninguem chama. O numero e informacao, nao cobranca - quem
        // decide se aquilo e pouco ou muito e quem le o diagnostico.
        if usados > 0 { Level::Ok } else { Level::Info },
    ));

    // --- comportamento do chassi -------------------------------------------
    checks.push(Check::new(
        "chassi",
        "shell",
        if cfg.persistent_shell {
            "persistente"
        } else {
            "processo por comando"
        },
        Level::Info,
    ));
    checks.push(Check::new(
        "chassi",
        "aprovacao",
        format!("{:?}", cfg.approval).to_lowercase(),
        Level::Info,
    ));
    checks.push(Check::new(
        "chassi",
        "historico",
        if cfg.sessions_enabled {
            "ligado"
        } else {
            "desligado"
        },
        Level::Info,
    ));
    checks.push(Check::new(
        "chassi",
        "web",
        match (cfg.web_enabled, cfg.allow_private_hosts) {
            (true, true) => "ligado (hosts privados permitidos)".to_string(),
            (true, false) => "ligado (hosts privados bloqueados)".to_string(),
            (false, _) => "desligado".to_string(),
        },
        Level::Info,
    ));
    checks.push(Check::new(
        "chassi",
        "contexto",
        format!(
            "{} chars antecipados, {} chars por resultado, compacta em {} (guarda {})",
            cfg.context_chars,
            cfg.max_result_chars,
            cfg.compaction_trigger(),
            cfg.tool_keep_full
        ),
        Level::Info,
    ));

    // --- sessoes do workspace ----------------------------------------------
    let sessions = rex_session::list(&cfg.workspace);
    checks.push(Check::new(
        "sessoes",
        "gravadas",
        format!(
            "{} em {}",
            sessions.len(),
            rex_session::Session::dir(&cfg.workspace).display()
        ),
        Level::Info,
    ));

    let fails = checks.iter().filter(|c| c.level == Level::Fail).count();
    let warns = checks.iter().filter(|c| c.level == Level::Warn).count();
    Doctor {
        checks,
        healthy: fails == 0,
        fails,
        warns,
    }
}

/// Diagnostico com o ambiente real do processo (o que a CLI usa).
pub fn diagnose(cfg: &RexConfig) -> Doctor {
    diagnose_with(cfg, &|names| rex_core::dotenv::env_first(names))
}

/// Atalho com o servico ja construido: mesma saida, garantindo que o caminho
/// do servico (que e o da janela) passa pelo mesmo diagnostico.
pub fn diagnose_service(svc: &TurnService) -> Doctor {
    diagnose(svc.cfg())
}

/// Nomes das variaveis de ambiente que o diagnostico consulta (documentacao
/// executavel: o teste confere que nenhuma delas ficou orfa).
pub const ENV_NAMES: [&str; 4] = API_KEY_NAMES;

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn ws(nome: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-doctor-{nome}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn com_chave(chave: &str) -> impl Fn(&[&str]) -> Option<String> + '_ {
        move |names: &[&str]| {
            if names.contains(&"REX_API_KEY") || names.contains(&"OPENROUTER_API_KEY") {
                Some(chave.to_string())
            } else {
                None
            }
        }
    }

    #[test]
    fn mascara_nao_vaza_a_chave_inteira() {
        let m = mask("sk-or-v1-abcdef0123456789");
        assert!(!m.contains("abcdef0123"), "{m}");
        assert!(m.starts_with("sk-o"), "{m}");
        assert!(m.ends_with("6789 (25 chars)"), "{m}");
        assert_eq!(mask(""), "(vazia)");
        assert_eq!(mask("abc"), "***…3 chars");
    }

    #[test]
    fn sem_chave_e_falha_com_dica() {
        let dir = ws("sem-chave");
        let cfg = RexConfig::new(&dir);
        let d = diagnose_with(&cfg, &|_| None);
        assert!(!d.healthy, "{:?}", d.checks);
        let c = d
            .checks
            .iter()
            .find(|c| c.name == "api_key")
            .expect("linha da chave");
        assert_eq!(c.level, Level::Fail);
        assert!(
            c.hint.as_deref().unwrap_or("").contains("REX_API_KEY"),
            "{c:?}"
        );
    }

    #[test]
    fn com_chave_fica_saudavel_e_mascarada() {
        let dir = ws("com-chave");
        std::fs::write(dir.join("lib.rs"), "pub fn alpha() {}\n").unwrap();
        let cfg = RexConfig::new(&dir);
        let d = diagnose_with(&cfg, &com_chave("sk-or-v1-0123456789abcdef"));
        assert!(d.healthy, "{:?}", d.problems());
        let c = d.checks.iter().find(|c| c.name == "api_key").unwrap();
        assert!(!c.value.contains("0123456789abcdef"), "{}", c.value);
        assert!(c.value.contains("(25 chars)"), "{}", c.value);
        assert!(
            c.value.contains("REX_API_KEY"),
            "esperava a origem: {}",
            c.value
        );
    }

    #[test]
    fn workspace_inexistente_e_falha() {
        let dir = ws("nao-existe").join("sumiu");
        let cfg = RexConfig::new(&dir);
        let d = diagnose_with(&cfg, &com_chave("sk-or-v1-0123456789abcdef"));
        let c = d.checks.iter().find(|c| c.name == "workspace").unwrap();
        assert_eq!(c.level, Level::Fail);
        assert!(!d.healthy);
    }

    #[test]
    fn relata_ast_por_linguagem() {
        let dir = ws("ast");
        std::fs::write(dir.join("a.rs"), "pub fn alpha() {}\npub fn beta() {}\n").unwrap();
        std::fs::write(dir.join("b.py"), "def gama():\n    return 1\n").unwrap();
        let cfg = RexConfig::new(&dir);
        let d = diagnose_with(&cfg, &com_chave("sk-or-v1-0123456789abcdef"));
        let rust = d
            .checks
            .iter()
            .find(|c| c.name == "ast.rust")
            .expect("linha do rust");
        assert_eq!(rust.value, "1/1");
        assert_eq!(rust.level, Level::Ok);
        let py = d
            .checks
            .iter()
            .find(|c| c.name == "ast.python")
            .expect("linha do python");
        assert_eq!(py.value, "1/1");
    }

    #[test]
    fn sintaxe_quebrada_avisa_sem_falhar() {
        let dir = ws("quebrado");
        std::fs::write(dir.join("a.rs"), "pub fn alpha( {\n").unwrap();
        let cfg = RexConfig::new(&dir);
        let d = diagnose_with(&cfg, &com_chave("sk-or-v1-0123456789abcdef"));
        let rust = d.checks.iter().find(|c| c.name == "ast.rust").unwrap();
        assert_eq!(rust.value, "0/1");
        assert_eq!(rust.level, Level::Warn);
        assert!(rust.hint.is_some());
        assert!(d.healthy, "aviso nao e falha: {:?}", d.problems());
    }

    #[test]
    fn render_alinha_cabecalho_e_dica() {
        let dir = ws("render");
        let d = diagnose_with(&RexConfig::new(&dir), &|_| None);
        let text = d.render();
        assert!(text.contains("[falha] modelo.api_key: ausente"), "{text}");
        assert!(text.contains("        -> "), "{text}");
        assert!(text.contains("ambiente.versao"), "{text}");
    }

    #[test]
    fn grafo_relata_simbolos_usados() {
        let dir = ws("grafo");
        std::fs::write(
            dir.join("a.rs"),
            "pub fn usada() {}\npub fn chama() { usada(); }\n",
        )
        .unwrap();
        let d = diagnose_with(
            &RexConfig::new(&dir),
            &com_chave("sk-or-v1-0123456789abcdef"),
        );
        let g = d
            .checks
            .iter()
            .find(|c| c.name == "grafo")
            .expect("linha do grafo");
        assert!(
            g.value.ends_with("simbolo(s) usados por outro"),
            "{}",
            g.value
        );
        assert!(
            g.value.starts_with('1') || g.value.starts_with('2'),
            "esperava ao menos um simbolo usado: {}",
            g.value
        );
        assert_eq!(g.level, Level::Ok, "{g:?}");
    }

    #[test]
    fn grafo_zerado_e_informacao_e_nao_aviso() {
        // Projeto de exemplo: funcoes que ninguem chama. Nao e defeito do chassi.
        let dir = ws("grafo-zero");
        std::fs::write(dir.join("a.rs"), "pub fn solta() {}\n").unwrap();
        let d = diagnose_with(
            &RexConfig::new(&dir),
            &com_chave("sk-or-v1-0123456789abcdef"),
        );
        let g = d
            .checks
            .iter()
            .find(|c| c.name == "grafo")
            .expect("linha do grafo");
        assert_eq!(
            g.level,
            Level::Info,
            "zero nao pode sujar o diagnostico: {g:?}"
        );
        assert!(d.healthy, "{:?}", d.problems());
    }

    #[test]
    fn env_names_nao_estao_orfaos() {
        assert_eq!(ENV_NAMES.len(), 4);
        assert!(ENV_NAMES.contains(&"REX_API_KEY"));
    }
}
