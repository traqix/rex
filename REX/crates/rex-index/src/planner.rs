use std::path::Path;

use rex_core::text::truncate_chars;
use rex_core::RexConfig;

use crate::index::Index;
use crate::symbols::Symbol;

/// Resultado da antecipacao deterministica: texto pronto para entrar em `messages[0]`.
#[derive(Debug, Clone, Default)]
pub struct ContextPlan {
    pub text: String,
    pub hits: usize,
    pub outline_symbols: usize,
    pub files_mentioned: Vec<String>,
    /// Arquivos afetados por mexer nos simbolos que o pedido nomeia (ADR-020).
    pub impact_refs: usize,
    pub chars: usize,
}

/// Monta o contexto antecipado do turno: mapa do projeto, outline dos arquivos citados,
/// busca lexical e os trechos onde os termos do pedido aparecem. Nao chama o modelo.
pub struct ContextPlanner;

impl ContextPlanner {
    pub fn plan(index: &Index, query: &str, cfg: &RexConfig) -> ContextPlan {
        let budget = cfg.context_chars;
        let mut out = String::new();
        let mentioned = mentioned_files(index, query);
        let mut outline_symbols = 0usize;

        out.push_str(&format!(
            "MAPA DO PROJETO (indice local, sem LLM): {} arquivos, {} fontes, {} simbolos\n",
            index.stats.files, index.stats.source_files, index.stats.symbols
        ));

        // 1) outline dos arquivos citados no pedido
        for path in mentioned.iter().take(3) {
            if let Some(file) = index.file(path) {
                let body = outline_of(file);
                if !body.is_empty() {
                    out.push_str(&format!("\nOUTLINE {path} ({} linhas)\n{body}", file.lines));
                    outline_symbols += file.symbols.len().min(cfg.outline_max_symbols);
                }
            }
        }

        // 2) busca por simbolo cujos nomes lembram termos do pedido
        let terms = query_terms(query);
        let mut hits = 0usize;
        let mut hit_block = String::new();
        for term in terms.iter().take(6) {
            for (path, sym) in index.find_symbols(term, 6) {
                if hit_block.lines().count() >= 24 {
                    break;
                }
                hits += 1;
                hit_block.push_str(&format!(
                    "- {}:{} {} {} {}\n",
                    path,
                    sym.line,
                    kind_label(sym),
                    sym.name,
                    sym.signature
                ));
            }
        }
        if !hit_block.is_empty() {
            out.push_str(&format!(
                "\nSIMBOLOS RELACIONADOS AO PEDIDO ({hits})\n{hit_block}"
            ));
        }

        // 2b) impacto: quem usa o que o pedido nomeia (ADR-020).
        let graph = crate::refs::RefGraph::build(index);
        let mut impact_refs = 0usize;
        let mut impact_block = String::new();
        for term in terms.iter().take(6) {
            for (path, sym) in index.find_symbols(term, 3) {
                let imp = graph.impact(&sym.name, crate::refs::DEFAULT_IMPACT_DEPTH);
                if imp.files.is_empty() {
                    continue;
                }
                impact_refs += imp.files.len();
                impact_block.push_str(&format!(
                    "IMPACTO de {} (em {}:{}): {} arquivo(s) ate {} salto(s)\n",
                    sym.name,
                    path,
                    sym.line,
                    imp.files.len(),
                    imp.max_depth
                ));
                for f in imp.files.iter().take(6) {
                    impact_block.push_str(&format!("  - {} (nivel {})\n", f.path, f.depth));
                }
            }
        }
        if !impact_block.is_empty() {
            out.push_str(&format!(
                "\nIMPACTO (quem usa o que foi pedido)\n{impact_block}"
            ));
        }

        // 3) linhas com os termos (busca lexical) - so se ainda houver orcamento
        if out.len() < budget {
            let lexical = lexical_hits(index, &terms, 12);
            if !lexical.is_empty() {
                out.push_str(&format!(
                    "\nTRECHOS COM OS TERMOS DO PEDIDO ({})\n{lexical}",
                    terms.join(", ")
                ));
            }
        }

        let text = truncate_chars(&out, budget).to_string();
        ContextPlan {
            chars: text.chars().count(),
            text,
            hits,
            outline_symbols,
            files_mentioned: mentioned,
            impact_refs,
        }
    }
}

fn outline_of(file: &crate::index::IndexedFile) -> String {
    let mut out = String::new();
    for sym in &file.symbols {
        out.push_str(&format!(
            "  {:>5}-{:<5} {} {}\n",
            sym.line,
            sym.end_line,
            kind_label(sym),
            sym.name
        ));
    }
    out
}

fn kind_label(sym: &Symbol) -> &'static str {
    use crate::symbols::SymbolKind::*;
    match sym.kind {
        Function => "fn",
        Method => "fn",
        Class => "class",
        Struct => "struct",
        Enum => "enum",
        Trait => "trait",
        Const => "const",
        Module => "module",
    }
}

/// Palavras do pedido com cara de identificador (>= 4 chars, nao-stopword).
pub fn query_terms(query: &str) -> Vec<String> {
    const STOP: [&str; 22] = [
        "para", "como", "onde", "porque", "isso", "esse", "essa", "este", "esta", "quais",
        "explique", "mostrar", "mostra", "favor", "sobre", "entre", "quando", "depois", "antes",
        "tudo", "mais", "voce",
    ];
    let mut out: Vec<String> = Vec::new();
    for raw in query.split(|c: char| !c.is_alphanumeric() && c != '_') {
        let t = raw.trim().to_lowercase();
        if t.len() < 4 || STOP.contains(&t.as_str()) {
            continue;
        }
        if !out.contains(&t) {
            out.push(t);
        }
    }
    out
}

/// Arquivos citados no pedido (por caminho relativo ou nome de arquivo).
fn mentioned_files(index: &Index, query: &str) -> Vec<String> {
    let q = query.replace('\\', "/").to_lowercase();
    let mut out = Vec::new();
    for file in &index.files {
        let p = file.path.to_lowercase();
        let base = p.rsplit('/').next().unwrap_or(&p).to_string();
        if !base.is_empty() && q.contains(&base) {
            out.push(file.path.clone());
            continue;
        }
        // caminho parcial: "rex-core/src/lib.rs"
        let tail: Vec<&str> = p.rsplitn(3, '/').collect();
        if tail.len() == 3 {
            let suffix = format!("{}/{}/{}", tail[2], tail[1], tail[0]);
            if q.contains(&suffix) && !out.contains(&file.path) {
                out.push(file.path.clone());
            }
        }
    }
    out
}

/// Linhas do projeto que contem algum dos termos (busca lexical bruta, limitada).
fn lexical_hits(index: &Index, terms: &[String], max: usize) -> String {
    if terms.is_empty() {
        return String::new();
    }
    let root = Path::new(&index.root);
    let mut out = String::new();
    let mut count = 0usize;
    for file in &index.files {
        let content = match std::fs::read_to_string(root.join(&file.path)) {
            Ok(c) => c,
            Err(_) => continue,
        };
        for (i, line) in content.lines().enumerate() {
            let low = line.to_lowercase();
            if terms.iter().any(|t| low.contains(t.as_str())) {
                out.push_str(&format!(
                    "{}:{}: {}\n",
                    file.path,
                    i + 1,
                    truncate_chars(line.trim(), 160)
                ));
                count += 1;
                if count >= max {
                    return out;
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_project(tag: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-plan-{tag}"));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(
            dir.join("rates.rs"),
            "pub fn rate_limit_retry() {\n    // espera 2s\n}\npub fn outro() {}\n",
        )
        .unwrap();
        dir
    }

    #[test]
    fn outline_do_arquivo_citado_aparece() {
        let dir = temp_project("outline");
        let idx = Index::build(&dir).unwrap();
        let cfg = RexConfig::new(&dir);
        let plan = ContextPlanner::plan(&idx, "explique rates.rs", &cfg);
        assert!(plan.text.contains("OUTLINE rates.rs"));
        assert!(plan.text.contains("rate_limit_retry"));
        assert_eq!(plan.files_mentioned, vec!["rates.rs"]);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn termos_do_pedido_viram_busca_lexical() {
        let dir = temp_project("lex");
        let idx = Index::build(&dir).unwrap();
        let cfg = RexConfig::new(&dir);
        let plan = ContextPlanner::plan(&idx, "onde esta o rate_limit?", &cfg);
        assert!(plan.text.contains("rate_limit"));
        assert!(plan.hits >= 1);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn orcamento_e_respeitado() {
        let dir = temp_project("budget");
        let idx = Index::build(&dir).unwrap();
        let mut cfg = RexConfig::new(&dir);
        cfg.context_chars = 40;
        let plan = ContextPlanner::plan(&idx, "rates.rs rate_limit", &cfg);
        assert!(plan.chars <= 40, "chars={}", plan.chars);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
