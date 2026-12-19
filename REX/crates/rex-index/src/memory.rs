//! Memoria do projeto (F8.8, ADR-051): fatos derivados do indice, duravel em disco.
//!
//! O REX nao guardava **nada** entre turnos alem de 1.200 chars de resumo de sessao
//! (ADR-024) e so quando havia sessao. Cada turno recomecava sem saber o comando de
//! teste, quais sao os modulos centrais nem o que ja foi tentado.
//!
//! Aqui ficam dois niveis, ambos deterministicos (sem LLM, sem chute):
//!
//! 1. **Fatos do projeto** — derivados do indice e do disco: pacotes e seus comandos
//!    de teste, entrypoints (binarios / `main.rs` / `__main__.py`), os modulos mais
//!    referenciados pelo `RefGraph`, e as convencoes detectadas. Regenerado quando a
//!    geracao do indice muda (`.rex/memory.generation`).
//! 2. **Notas de sessao** — o que os turnos fecharam: arquivos-chave e o ultimo pedido
//!    por sessao, em `.rex/memory.jsonl` (append-only, uma linha por turno fechado).
//!
//! O texto sai em `render()` como bloco proprio (`=== MEMORIA DO PROJETO ===`), que o
//! `turn.rs` injeta em `messages[0]` **depois** das regras fixas e **antes** da
//! antecipacao volatil: e' o que mantem o prefixo do cache estavel (F8.9).

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::index::Index;
use crate::symbols::Lang;

/// Diretorio relativo a raiz do workspace (o mesmo `.rex` do cache e das sessoes).
pub const DIR: &str = ".rex";
/// Arquivo dos fatos derivados do indice (texto que entra no prompt).
pub const FILE: &str = ".rex/memory.md";
/// Arquivo das notas de sessao (append-only, uma linha JSON por turno fechado).
pub const NOTES: &str = ".rex/memory.jsonl";
/// Marca a geracao do indice que produziu os fatos: se mudar, regenera.
pub const GENERATION: &str = ".rex/memory.generation";
/// Teto padrao de chars do bloco de memoria no prompt.
pub const DEFAULT_CHARS: usize = 1_500;
/// Quantos modulos centrais listar.
pub const CENTRAL_MODULES: usize = 8;
/// Quantas notas de sessao entram no bloco.
pub const RECENT_NOTES: usize = 5;

/// Um pacote do workspace e o comando que roda os testes dele.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Package {
    /// Diretorio do pacote (`"."` na raiz).
    pub dir: String,
    /// Nome declarado, quando houver.
    pub name: String,
    /// Comando de teste descoberto pelos marcadores de build (ADR-034).
    pub test_cmd: String,
}

/// Fatos derivados do indice: o que o projeto **e'**, sem depender do pedido.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Facts {
    /// Pacotes e comandos de teste.
    pub packages: Vec<Package>,
    /// Entrypoints: `main.rs`, bins, `__main__.py`, `index.js`...
    pub entrypoints: Vec<String>,
    /// Modulos mais referenciados pelo grafo (ADR-020).
    pub central: Vec<String>,
    /// Convencoes detectadas (ex.: `testes em tests/`, `AST em 6 linguagens`).
    pub conventions: Vec<String>,
    /// Arquivos-fonte e simbolos indexados.
    pub files: usize,
    pub symbols: usize,
    /// Geracao do indice que produziu isto (`Index::stats.generation`, se houver).
    pub generation: u64,
}

/// Uma nota de sessao: o que um turno fechado deixou.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Note {
    /// Instante (ms desde a epoch).
    pub at_ms: u64,
    /// Sessao de onde veio (vazio = turno sem sessao).
    #[serde(default)]
    pub session: String,
    /// Pedido, em uma linha.
    pub query: String,
    /// Arquivos tocados no turno.
    #[serde(default)]
    pub files: Vec<String>,
    /// Motivo de parada.
    #[serde(default)]
    pub stop: String,
}

/// Caminho do arquivo de fatos.
pub fn facts_path(root: &Path) -> PathBuf {
    root.join(FILE)
}

/// Caminho das notas.
pub fn notes_path(root: &Path) -> PathBuf {
    root.join(NOTES)
}

/// Caminho da marca de geracao.
pub fn generation_path(root: &Path) -> PathBuf {
    root.join(GENERATION)
}

/// Descobre os pacotes do workspace pelos marcadores de build (ADR-034).
///
/// Deterministico e barato: le no maximo dois niveis de diretorio, so os marcadores
/// conhecidos. Nao usa shell nem rede.
pub fn discover_packages(root: &Path) -> Vec<Package> {
    let mut out: Vec<Package> = Vec::new();
    let mut dirs: Vec<PathBuf> = vec![root.to_path_buf()];
    if let Ok(rd) = std::fs::read_dir(root) {
        for e in rd.flatten() {
            let p = e.path();
            if p.is_dir() {
                let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
                if !name.starts_with('.') && name != "target" && name != "node_modules" {
                    dirs.push(p);
                }
            }
        }
    }
    for dir in dirs {
        let rel = dir
            .strip_prefix(root)
            .map(|p| {
                let s = p.to_string_lossy().replace('\\', "/");
                if s.is_empty() {
                    ".".to_string()
                } else {
                    s
                }
            })
            .unwrap_or_else(|_| ".".to_string());
        if let Some(pkg) = package_at(&dir, &rel) {
            out.push(pkg);
        }
    }
    out.sort_by(|a, b| a.dir.cmp(&b.dir));
    out
}

/// Um pacote num diretorio, se houver marcador conhecido.
fn package_at(dir: &Path, rel: &str) -> Option<Package> {
    if dir.join("Cargo.toml").is_file() {
        let raw = std::fs::read_to_string(dir.join("Cargo.toml")).unwrap_or_default();
        let name = raw
            .lines()
            .find_map(|l| l.trim().strip_prefix("name"))
            .and_then(|r| r.split('=').nth(1))
            .map(|v| v.trim().trim_matches('"').to_string())
            .unwrap_or_default();
        return Some(Package {
            dir: rel.to_string(),
            name,
            test_cmd: "cargo test".to_string(),
        });
    }
    if dir.join("package.json").is_file() {
        let raw = std::fs::read_to_string(dir.join("package.json")).unwrap_or_default();
        let name = raw
            .lines()
            .find_map(|l| l.trim().strip_prefix("\"name\""))
            .and_then(|r| r.split(':').nth(1))
            .map(|v| v.trim().trim_end_matches(',').trim_matches('"').to_string())
            .unwrap_or_default();
        let script = if raw.contains("\"test\"") {
            "npm test"
        } else {
            "npx vitest run"
        };
        return Some(Package {
            dir: rel.to_string(),
            name,
            test_cmd: script.to_string(),
        });
    }
    if dir.join("pyproject.toml").is_file() || dir.join("pytest.ini").is_file() {
        let raw = std::fs::read_to_string(dir.join("pyproject.toml")).unwrap_or_default();
        let name = raw
            .lines()
            .find_map(|l| l.trim().strip_prefix("name"))
            .and_then(|r| r.split('=').nth(1))
            .map(|v| v.trim().trim_matches('"').to_string())
            .unwrap_or_default();
        return Some(Package {
            dir: rel.to_string(),
            name,
            test_cmd: "pytest -q".to_string(),
        });
    }
    None
}

/// Entrypoints conhecidos: `main.rs`, `bin/*.rs`, `__main__.py`, `index.js|ts`.
pub fn entrypoints(index: &Index) -> Vec<String> {
    let mut out = Vec::new();
    for f in &index.files {
        let p = f.path.replace('\\', "/");
        let base = p.rsplit('/').next().unwrap_or(&p);
        let hit = match f.lang {
            Lang::Rust => base == "main.rs" || p.contains("/bin/"),
            Lang::Python => base == "__main__.py" || base == "main.py",
            Lang::JsTs => base == "index.ts" || base == "index.js",
            _ => false,
        };
        if hit {
            out.push(p);
        }
    }
    out.sort();
    out.truncate(CENTRAL_MODULES * 2);
    out
}

/// Modulos mais referenciados: ordena por referencias recebidas do grafo.
pub fn central_modules(index: &Index, graph: &crate::refs::RefGraph) -> Vec<String> {
    let mut score: std::collections::BTreeMap<String, usize> = std::collections::BTreeMap::new();
    for f in &index.files {
        for s in &f.symbols {
            // Quem e' usado por muita gente e' o centro do projeto: e' por ai que se
            // comeca a ler. `referencers` ja resolve declaracao/usos no grafo (ADR-020).
            let n = graph.referencers(&s.name).len();
            if n > 0 {
                *score.entry(s.name.clone()).or_insert(0) += n;
            }
        }
    }
    let mut ranked: Vec<(usize, String)> = score
        .into_iter()
        .map(|(name, n)| (n, name))
        .collect();
    ranked.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
    ranked
        .into_iter()
        .take(CENTRAL_MODULES)
        .map(|(_, name)| name)
        .collect()
}

/// Convencoes detectadas por presenca de diretorios/arquivos conhecidos.
pub fn conventions(root: &Path, index: &Index) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    if root.join("tests").is_dir() {
        out.push("testes em tests/".to_string());
    }
    if root.join(".github").is_dir() {
        out.push("CI em .github/".to_string());
    }
    if root.join("README.md").is_file() {
        out.push("README.md na raiz".to_string());
    }
    let ast_files = index.files.iter().filter(|f| f.ast).count();
    if ast_files > 0 {
        out.push(format!("AST real em {ast_files} arquivo(s)"));
    }
    let langs: std::collections::BTreeSet<String> = index
        .files
        .iter()
        .filter(|f| f.lang != Lang::Other)
        .map(|f| format!("{:?}", f.lang))
        .collect();
    if !langs.is_empty() {
        out.push(format!(
            "linguagens: {}",
            langs.into_iter().collect::<Vec<_>>().join(", ")
        ));
    }
    out
}

/// Monta os fatos a partir do indice e do workspace.
pub fn build_facts(root: &Path, index: &Index, graph: &crate::refs::RefGraph) -> Facts {
    Facts {
        packages: discover_packages(root),
        entrypoints: entrypoints(index),
        central: central_modules(index, graph),
        conventions: conventions(root, index),
        files: index.files.len(),
        symbols: index.files.iter().map(|f| f.symbols.len()).sum(),
        generation: 0,
    }
}

/// Renderiza os fatos em markdown curto (o texto que entra no prompt).
pub fn render_facts(facts: &Facts) -> String {
    let mut out = String::from("=== MEMORIA DO PROJETO (fatos derivados do indice) ===\n");
    out.push_str(&format!(
        "arquivos indexados: {} · simbolos: {}\n",
        facts.files, facts.symbols
    ));
    if !facts.packages.is_empty() {
        out.push_str("\npacotes e comando de teste:\n");
        for p in &facts.packages {
            let name = if p.name.is_empty() { "-" } else { &p.name };
            out.push_str(&format!("  {} ({}) -> {}\n", p.dir, name, p.test_cmd));
        }
    }
    if !facts.entrypoints.is_empty() {
        out.push_str(&format!("\nentrypoints: {}\n", facts.entrypoints.join(", ")));
    }
    if !facts.central.is_empty() {
        out.push_str(&format!(
            "\nsimbolos mais referenciados: {}\n",
            facts.central.join(", ")
        ));
    }
    if !facts.conventions.is_empty() {
        out.push_str(&format!("\nconvencoes: {}\n", facts.conventions.join(" · ")));
    }
    out
}

/// Le as notas de sessao (as linhas invalidas sao ignoradas).
pub fn read_notes(root: &Path) -> Vec<Note> {
    let Ok(raw) = std::fs::read_to_string(notes_path(root)) else {
        return Vec::new();
    };
    raw.lines()
        .filter(|l| !l.trim().is_empty())
        .filter_map(|l| serde_json::from_str::<Note>(l).ok())
        .collect()
}

/// Grava uma nota de sessao (append-only). Falha de disco nunca derruba o turno.
pub fn append_note(root: &Path, note: &Note) -> std::io::Result<()> {
    let path = notes_path(root);
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    use std::io::Write;
    let mut f = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)?;
    let raw = serde_json::to_string(note).map_err(std::io::Error::other)?;
    writeln!(f, "{raw}")
}

/// Grava os fatos em `.rex/memory.md` e a marca de geracao.
pub fn write_facts(root: &Path, facts: &Facts) -> std::io::Result<()> {
    let path = facts_path(root);
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    std::fs::write(&path, render_facts(facts))?;
    std::fs::write(generation_path(root), facts.generation.to_string())
}

/// Bloco de memoria pronto para o prompt: fatos + notas recentes, dentro de `max_chars`.
///
/// Le do disco — nao regenera. Quem regenera e' [`refresh`], chamado pelo turno quando
/// a geracao do indice muda.
pub fn render(root: &Path, max_chars: usize) -> String {
    render_scoped(root, max_chars, None)
}

/// Mesmo bloco, mas com as notas **restritas a uma sessao** (ADR-030).
///
/// Os dois niveis de memoria tem escopos diferentes, de proposito:
/// - **fatos** do projeto sao do workspace — valem para qualquer sessao (e' o que
///   sobrevive ao processo, ADR-051);
/// - **notas** sao de sessao: o que foi tentado no turno anterior daquela conversa.
///   Misturar notas de outra sessao faria a sessao nova "lembrar" de um pedido que
///   nunca fez — exatamente o que o ADR-030 proibe (sessao nova comeca limpa).
///
/// `session = None` devolve todas as notas (comportamento de [`render`], usado por
/// quem quer o texto completo: diagnostico, testes e a CLI sem sessao).
pub fn render_scoped(root: &Path, max_chars: usize, session: Option<&str>) -> String {
    let mut out = String::new();
    if let Ok(facts) = std::fs::read_to_string(facts_path(root)) {
        out.push_str(facts.trim_end());
        out.push('\n');
    }
    let notes: Vec<Note> = match session {
        Some(id) if !id.is_empty() => read_notes(root)
            .into_iter()
            .filter(|n| n.session == id)
            .collect(),
        // Sem sessao: turno avulso (CLI sem historico). So' notas tambem sem sessao,
        // para nao vazar conversa de sessao para um turno que nao e' dela.
        Some(_) => read_notes(root)
            .into_iter()
            .filter(|n| n.session.is_empty())
            .collect(),
        None => read_notes(root),
    };
    if !notes.is_empty() {
        out.push_str("\n=== NOTAS DE SESSOES ANTERIORES ===\n");
        let start = notes.len().saturating_sub(RECENT_NOTES);
        for n in &notes[start..] {
            out.push_str(&format!("- [{}] {}", fmt_ms(n.at_ms), clip(&n.query, 120)));
            if !n.files.is_empty() {
                out.push_str(&format!(" (arquivos: {})", n.files.join(", ")));
            }
            if !n.stop.is_empty() {
                out.push_str(&format!(" · {}", n.stop));
            }
            out.push('\n');
        }
    }
    let out = out.trim_end().to_string();
    if max_chars == 0 || out.chars().count() <= max_chars {
        return out;
    }
    let head: String = out.chars().take(max_chars).collect();
    format!("{}\n[cortado em {max_chars}]", head.trim_end())
}

/// Regenera os fatos se a geracao do indice mudou (ou se o arquivo nao existe).
///
/// Devolve `true` quando regravou. Barato no caso comum: uma leitura de arquivo curto.
pub fn refresh(root: &Path, index: &Index, graph: &crate::refs::RefGraph, generation: u64) -> bool {
    let atual = std::fs::read_to_string(generation_path(root))
        .ok()
        .and_then(|s| s.trim().parse::<u64>().ok())
        .unwrap_or(u64::MAX);
    if atual == generation && facts_path(root).is_file() {
        return false;
    }
    let mut facts = build_facts(root, index, graph);
    facts.generation = generation;
    write_facts(root, &facts).is_ok()
}

/// Instante em ms formatado curto (`AAAA-MM-DD HH:MM`), em UTC.
fn fmt_ms(ms: u64) -> String {
    let secs = ms / 1000;
    let days = secs / 86_400;
    let rem = secs % 86_400;
    let (y, m, d) = civil_from_days(days as i64);
    format!("{y:04}-{m:02}-{d:02} {:02}:{:02}", rem / 3600, (rem % 3600) / 60)
}

/// Dias desde a epoch -> (ano, mes, dia) no calendario gregoriano (algoritmo de Hinnant).
fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

/// Colapsa espacos e corta em `max` chars (em fronteira de char).
pub fn clip(s: &str, max: usize) -> String {
    let clean = s.split_whitespace().collect::<Vec<_>>().join(" ");
    if clean.chars().count() <= max {
        return clean;
    }
    let head: String = clean.chars().take(max).collect();
    format!("{}…", head.trim_end())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ws(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-mem-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn descobre_cargo_e_comando_de_teste() {
        let dir = ws("cargo");
        std::fs::write(
            dir.join("Cargo.toml"),
            "[package]\nname = \"demo\"\nversion = \"0.1.0\"\n",
        )
        .unwrap();
        let pkgs = discover_packages(&dir);
        assert_eq!(pkgs.len(), 1, "{pkgs:?}");
        assert_eq!(pkgs[0].dir, ".");
        assert_eq!(pkgs[0].name, "demo");
        assert_eq!(pkgs[0].test_cmd, "cargo test");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn descobre_pacotes_em_subdiretorios() {
        let dir = ws("sub");
        let sub = dir.join("web");
        std::fs::create_dir_all(&sub).unwrap();
        std::fs::write(sub.join("package.json"), "{\"name\": \"web\", \"scripts\": {\"test\": \"vitest\"}}")
            .unwrap();
        std::fs::write(dir.join("Cargo.toml"), "[package]\nname = \"core\"\n").unwrap();
        let pkgs = discover_packages(&dir);
        let dirs: Vec<&str> = pkgs.iter().map(|p| p.dir.as_str()).collect();
        assert!(dirs.contains(&"."), "{dirs:?}");
        assert!(dirs.contains(&"web"), "{dirs:?}");
        let web = pkgs.iter().find(|p| p.dir == "web").unwrap();
        assert_eq!(web.test_cmd, "npm test");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn notas_sobrevivem_ao_processo() {
        let dir = ws("notas");
        append_note(
            &dir,
            &Note {
                at_ms: 1_700_000_000_000,
                session: "s1".into(),
                query: "leia o Cargo.toml".into(),
                files: vec!["Cargo.toml".into()],
                stop: "completed".into(),
            },
        )
        .unwrap();
        let notes = read_notes(&dir);
        assert_eq!(notes.len(), 1, "{notes:?}");
        assert_eq!(notes[0].query, "leia o Cargo.toml");
        let bloco = render(&dir, 0);
        assert!(bloco.contains("NOTAS DE SESSOES"), "{bloco}");
        assert!(bloco.contains("leia o Cargo.toml"), "{bloco}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn render_respeita_o_orcamento() {
        let dir = ws("orcamento");
        let facts = Facts {
            files: 10,
            symbols: 42,
            ..Facts::default()
        };
        write_facts(&dir, &facts).unwrap();
        for i in 0..10 {
            append_note(
                &dir,
                &Note {
                    at_ms: 1_700_000_000_000 + i,
                    session: String::new(),
                    query: format!("pedido numero {i} com bastante texto para ocupar espaco"),
                    files: Vec::new(),
                    stop: "completed".into(),
                },
            )
            .unwrap();
        }
        let bloco = render(&dir, 200);
        assert!(bloco.chars().count() <= 240, "{}", bloco.chars().count());
        assert!(bloco.contains("cortado em 200"), "{bloco}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn refresh_so_regenera_quando_a_geracao_muda() {
        let dir = ws("geracao");
        let index = Index::default();
        let graph = crate::refs::RefGraph::default();
        assert!(refresh(&dir, &index, &graph, 1), "1a vez grava");
        assert!(!refresh(&dir, &index, &graph, 1), "mesma geracao nao regrava");
        assert!(refresh(&dir, &index, &graph, 2), "geracao nova regrava");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// ADR-053 (F8.10): as notas sao da sessao que as produziu. Sessao nova le os
    /// FATOS do projeto (valem para qualquer sessao) mas nao herda o pedido da anterior
    /// — e' o que o ADR-030 exige: "sessao nova comeca limpa".
    #[test]
    fn notas_sao_escopadas_por_sessao() {
        let dir = ws("escopo");
        write_facts(
            &dir,
            &Facts {
                files: 3,
                symbols: 9,
                ..Facts::default()
            },
        )
        .unwrap();
        for (s, q) in [("s-antiga", "pedido da sessao antiga"), ("s-nova", "pedido novo")] {
            append_note(
                &dir,
                &Note {
                    at_ms: 1_700_000_000_000,
                    session: s.to_string(),
                    query: q.to_string(),
                    files: Vec::new(),
                    stop: "completed".into(),
                },
            )
            .unwrap();
        }

        let nova = render_scoped(&dir, 0, Some("s-nova"));
        assert!(nova.contains("MEMORIA DO PROJETO"), "fatos sempre entram: {nova}");
        assert!(nova.contains("pedido novo"), "{nova}");
        assert!(
            !nova.contains("pedido da sessao antiga"),
            "nota de outra sessao nao vaza (ADR-030): {nova}"
        );

        // Sem sessao (None) o render devolve tudo: e' o texto de diagnostico/testes.
        let todas = render(&dir, 0);
        assert!(todas.contains("pedido da sessao antiga"), "{todas}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn data_civil_do_instante_esta_correta() {
        // 2024-01-15 12:00:00 UTC
        assert_eq!(fmt_ms(1_705_320_000_000), "2024-01-15 12:00");
        // epoch
        assert_eq!(fmt_ms(0), "1970-01-01 00:00");
    }
}
