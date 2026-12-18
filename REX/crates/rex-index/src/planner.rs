use std::path::Path;

use rex_core::text::truncate_chars;
use rex_core::RexConfig;

use crate::index::Index;
use crate::rank;
use crate::refs::RefGraph;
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
    /// Linhas lexicais entregues (F8.7): prova de que o bloco lexical viveu.
    pub lexical_lines: usize,
}

/// Monta o contexto antecipado do turno: mapa do projeto, outline dos arquivos citados,
/// simbolos rankeados, impacto pelo grafo e trechos lexicais pontuados. Nao chama o
/// modelo.
///
/// **Orcamento por bloco (F8.7, ADR-050):** cada bloco tem a sua fatia
/// ([`rank::slices`]) e o corte acontece **dentro** dela. Antes tudo era concatenado e
/// um `truncate_chars` no fim matava justamente o bloco lexical — o mais valioso —
/// quando o pedido nomeava muitos arquivos.
pub struct ContextPlanner;

impl ContextPlanner {
    pub fn plan(index: &Index, query: &str, cfg: &RexConfig) -> ContextPlan {
        let slices = rank::slices(cfg.context_chars);
        let mentioned = mentioned_files(index, query);
        let terms = query_terms(query);
        let graph = RefGraph::build(index);
        let mut out = String::new();
        let mut outline_symbols = 0usize;

        // 0) mapa do projeto — barato, sempre cabe na fatia.
        let map_block = truncate_chars(
            &format!(
                "MAPA DO PROJETO (indice local, sem LLM): {} arquivos, {} fontes, {} simbolos\n",
                index.stats.files, index.stats.source_files, index.stats.symbols
            ),
            slices.map,
        )
        .to_string();
        out.push_str(&map_block);

        // 1) outline dos arquivos citados no pedido (fatia propria).
        let mut outline_block = String::new();
        for path in mentioned.iter().take(3) {
            if let Some(file) = index.file(path) {
                let body = outline_of(file, cfg.outline_max_symbols);
                if !body.is_empty() {
                    outline_block.push_str(&format!(
                        "\nOUTLINE {path} ({} linhas)\n{body}",
                        file.lines
                    ));
                    outline_symbols += file.symbols.len().min(cfg.outline_max_symbols);
                }
            }
        }
        out.push_str(truncate_chars(&outline_block, slices.outline));

        // 2) simbolos rankeados pelo pedido (F8.7): casamento exato > prefixo > contem,
        //    ponderado por IDF, `pub` e uso no grafo. O que o outline ja' entregou nao
        //    viaja de novo (`skip`).
        let ja_entregues: Vec<String> = mentioned
            .iter()
            .filter_map(|p| index.file(p))
            .flat_map(|f| f.symbols.iter().map(|s| s.name.clone()))
            .collect();
        let ranked = rank::rank_symbols(index, &graph, &terms, &ja_entregues, 24);
        let mut hits = 0usize;
        let mut hit_block = String::new();
        for r in &ranked {
            hits += 1;
            hit_block.push_str(&format!(
                "- {}:{} {} {} {}\n",
                r.path, r.line, r.kind, r.name, r.signature
            ));
        }
        if !hit_block.is_empty() {
            out.push_str(truncate_chars(
                &format!("\nSIMBOLOS RELACIONADOS AO PEDIDO ({hits})\n{hit_block}"),
                slices.symbols,
            ));
        }

        // 2b) impacto: quem usa o que o pedido nomeia (ADR-020). Usa o MESMO rank:
        //     antes pegava os 3 primeiros por ordem de disco, nao os mais relevantes.
        let mut impact_refs = 0usize;
        let mut impact_block = String::new();
        for r in ranked.iter().take(3) {
            let imp = graph.impact(&r.name, crate::refs::DEFAULT_IMPACT_DEPTH);
            if imp.files.is_empty() {
                continue;
            }
            impact_refs += imp.files.len();
            impact_block.push_str(&format!(
                "IMPACTO de {} (em {}:{}): {} arquivo(s) ate {} salto(s)\n",
                r.name,
                r.path,
                r.line,
                imp.files.len(),
                imp.max_depth
            ));
            for f in imp.files.iter().take(6) {
                impact_block.push_str(&format!("  - {} (nivel {})\n", f.path, f.depth));
            }
        }
        if !impact_block.is_empty() {
            out.push_str(truncate_chars(
                &format!("\nIMPACTO (quem usa o que foi pedido)\n{impact_block}"),
                slices.impact,
            ));
        }

        // 3) trechos lexicais PONTUADOS (BM25 simplificado) na fatia reservada.
        //    A fatia e' garantida: mesmo com o orcamento curto, o bloco lexical tem
        //    o seu espaco (era o primeiro a morrer no `truncate_chars` do fim).
        let max_hits = (slices.lexical / 60).max(3);
        // `prefetch_lines` (morto ate' aqui) passa a limitar quantos arquivos a busca
        // lexical varre: knob real, com piso de 64 para nao degradar projeto pequeno.
        let found = rank::search_lines(
            index,
            &terms,
            max_hits,
            (cfg.prefetch_lines as usize).max(64),
        );
        let mut lexical_lines = 0usize;
        if !found.is_empty() {
            let mut lexical = format!(
                "\nTRECHOS COM OS TERMOS DO PEDIDO ({})\n",
                terms.join(", ")
            );
            for h in &found {
                lexical.push_str(&format!(
                    "{}:{}: {}\n",
                    h.path,
                    h.line,
                    truncate_chars(&h.text, 160)
                ));
                lexical_lines += 1;
            }
            out.push_str(truncate_chars(&lexical, slices.lexical));
        }

        let text = truncate_chars(&out, cfg.context_chars).to_string();
        ContextPlan {
            chars: text.chars().count(),
            text,
            hits,
            outline_symbols,
            files_mentioned: mentioned,
            impact_refs,
            lexical_lines,
        }
    }
}

fn outline_of(file: &crate::index::IndexedFile, max_symbols: usize) -> String {
    let mut out = String::new();
    for sym in file.symbols.iter().take(max_symbols) {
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

/// Mantido para quem chamava a busca lexical antiga: delega ao rank (F8.7).
#[allow(dead_code)]
fn lexical_hits(index: &Index, terms: &[String], max: usize) -> String {
    if terms.is_empty() {
        return String::new();
    }
    let root = Path::new(&index.root);
    let _ = root;
    let mut out = String::new();
    for h in rank::search_lines(index, terms, max, 256) {
        out.push_str(&format!(
            "{}:{}: {}\n",
            h.path,
            h.line,
            truncate_chars(&h.text, 160)
        ));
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
        assert!(plan.lexical_lines >= 1, "{plan:?}");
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

    /// F8.7 (ADR-050): "onde o rate_limit e' usado" tem de trazer o simbolo certo
    /// primeiro, e a ordem em que os arquivos entram no indice nao pode mudar isso.
    #[test]
    fn simbolo_certo_vem_primeiro_em_qualquer_ordem_de_indice() {
        let dir = std::env::temp_dir().join("rex-plan-rank");
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        // `aaa.rs` tem o nome PARECIDO; `zzz.rs` tem o nome EXATO.
        std::fs::write(dir.join("aaa.rs"), "pub fn rate_limit_extra() {}\n").unwrap();
        std::fs::write(dir.join("zzz.rs"), "pub fn rate_limit() {}\n").unwrap();
        std::fs::write(
            dir.join("mmm.rs"),
            "pub fn usa() { rate_limit(); }\n",
        )
        .unwrap();
        let idx = Index::build(&dir).unwrap();
        let cfg = RexConfig::new(&dir);
        let plan = ContextPlanner::plan(&idx, "onde o rate_limit e usado", &cfg);
        let bloco = plan
            .text
            .split("SIMBOLOS RELACIONADOS AO PEDIDO")
            .nth(1)
            .unwrap_or_default();
        let primeira = bloco
            .lines()
            .find(|l| l.starts_with("- "))
            .unwrap_or_default();
        assert!(
            primeira.contains("rate_limit ") || primeira.ends_with("rate_limit"),
            "o casamento exato tem de ser a primeira linha: {primeira:?}\n{bloco}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// F8.7: o bloco lexical sobrevive mesmo quando o pedido nomeia varios arquivos
    /// (antes ele era o primeiro a morrer no corte do fim).
    #[test]
    fn bloco_lexical_tem_fatia_garantida() {
        let dir = std::env::temp_dir().join("rex-plan-slice");
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let mut body = String::new();
        for i in 0..60 {
            body.push_str(&format!("pub fn simbolo_{i}() -> u32 {{ {i} }}\n"));
        }
        for name in ["a.rs", "b.rs", "c.rs"] {
            std::fs::write(dir.join(name), &body).unwrap();
        }
        std::fs::write(dir.join("usa.rs"), "fn chama() { simbolo_7(); }\n").unwrap();
        let idx = Index::build(&dir).unwrap();
        let mut cfg = RexConfig::new(&dir);
        cfg.context_chars = 2_000;
        let plan = ContextPlanner::plan(&idx, "a.rs b.rs c.rs simbolo_7", &cfg);
        assert!(
            plan.lexical_lines >= 1,
            "o bloco lexical tem de sobreviver: {plan:?}"
        );
        assert!(plan.chars <= 2_000, "chars={}", plan.chars);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
