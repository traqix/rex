//! Rank de aquisicao (F8.7, ADR-050): o que entra na antecipacao e' escolhido por
//! **pontuacao**, nao pela ordem em que o disco foi varrido.
//!
//! Antes: `lexical_hits` lia os arquivos na ordem do indice e parava nas primeiras 12
//! linhas que casavam com qualquer termo — sem score, sem IDF, sem teto de bytes. Um
//! termo comum (`config`, `path`) enchia o bloco e o simbolo que o pedido nomeava nao
//! aparecia. Aqui cada candidato ganha nota e o bloco e' o topo do ranking.
//!
//! Zero LLM, zero dependencia externa: BM25 simplificado (TF saturado + IDF).

use std::collections::BTreeMap;

use crate::index::Index;
use crate::refs::RefGraph;
use crate::symbols::Symbol;

/// Peso de cada tipo de casamento entre termo e nome do simbolo (F8.7).
pub const W_EXACT: f32 = 100.0;
pub const W_PREFIX: f32 = 60.0;
/// Nome contem o termo (ou o termo contem o nome): ainda e' bom sinal.
pub const W_CONTAINS: f32 = 40.0;
/// Bônus de `pub`: o que e' publico e' superficie de API, vale mais no contexto.
pub const W_PUB: f32 = 15.0;
/// Bônus por uso no grafo (quem usa o simbolo): saturado em `W_USED_MAX` usos.
pub const W_USED: f32 = 12.0;
pub const W_USED_MAX: usize = 8;

/// Teto de bytes que a busca lexical le do disco por chamada (F8.10, ADR-053).
///
/// Antes `search_lines` fazia `read_to_string` em cada arquivo candidato sem limite
/// nenhum: um unico log de 50 MB no indice custava 50 MB de leitura por pedido, mesmo
/// que as linhas pontuadas ja' estivessem nas primeiras. Agora a varredura para ao
/// cruzar o teto — o ranking do que ja' foi lido continua valendo.
pub const MAX_SCAN_BYTES: usize = 4 * 1024 * 1024;

/// Peso do casamento do termo com o **nome** do simbolo.
pub fn name_match(term: &str, name: &str) -> f32 {
    let t = term.to_lowercase();
    let n = name.to_lowercase();
    if n == t {
        return W_EXACT;
    }
    if n.starts_with(&t) {
        // Prefixo curto e' sinal fraco: `ra` casa com meio mundo.
        return if t.len() >= 4 { W_PREFIX } else { W_CONTAINS };
    }
    if n.contains(&t) {
        return W_CONTAINS;
    }
    0.0
}

/// IDF do termo no indice: `ln(1 + N / (1 + df))`.
///
/// N = arquivos do indice; df = arquivos onde algum simbolo contem o termo no nome.
/// Termo que aparece em tudo tem IDF perto de 0; termo raro domina o ranking.
pub fn idf(index: &Index, term: &str) -> f32 {
    let n = index.files.len().max(1) as f32;
    let t = term.to_lowercase();
    let df = index
        .files
        .iter()
        .filter(|f| {
            f.symbols
                .iter()
                .any(|s| s.name.to_lowercase().contains(&t))
        })
        .count() as f32;
    (1.0 + n / (1.0 + df)).ln()
}

/// Um simbolo pontuado, pronto para virar linha do bloco de contexto.
#[derive(Debug, Clone, PartialEq)]
pub struct Ranked {
    pub path: String,
    pub line: u32,
    pub score: f32,
    pub kind: String,
    pub name: String,
    pub signature: String,
}

/// Rankeia os simbolos do indice pelos termos do pedido (F8.7).
///
/// `skip` = nomes ja' entregues no bloco anterior (outline): o mesmo simbolo nao viaja
/// duas vezes. A ordem de entrada dos arquivos no indice **nao** decide o resultado:
/// o empate e' resolvido por `(path, line)`, canonico.
pub fn rank_symbols(
    index: &Index,
    graph: &RefGraph,
    terms: &[String],
    skip: &[String],
    max: usize,
) -> Vec<Ranked> {
    if terms.is_empty() || max == 0 {
        return Vec::new();
    }
    let weights: Vec<f32> = terms.iter().map(|t| idf(index, t)).collect();
    let mut out: Vec<Ranked> = Vec::new();
    for (path, sym) in index.symbols() {
        if skip.iter().any(|s| s == &sym.name) {
            continue;
        }
        let mut score = 0.0f32;
        for (term, w) in terms.iter().zip(weights.iter()) {
            let m = name_match(term, &sym.name);
            if m > 0.0 {
                // * w.max(0.01): o IDF so' ordena dentro do mesmo tipo de casamento
                // quando os nomes empatam; nunca anula um casamento exato.
                score += m * (0.5 + w);
            }
        }
        if score <= 0.0 {
            continue;
        }
        // Sinal de superficie publica e de uso real (o que o resto do codigo chama).
        if sym.signature.contains("pub ") {
            score += W_PUB;
        }
        let used = graph.referencers(&sym.name).len();
        if used > 0 {
            score += W_USED * (used.min(W_USED_MAX) as f32 / W_USED_MAX as f32);
        }
        out.push(Ranked {
            path: path.to_string(),
            line: sym.line,
            score,
            kind: kind_of(sym),
            name: sym.name.clone(),
            signature: sym.signature.clone(),
        });
    }
    // Mais bem pontuado primeiro; empate por caminho/linha (deterministico).
    out.sort_by(|a, b| {
        b.score
            .partial_cmp(&a.score)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.path.cmp(&b.path))
            .then_with(|| a.line.cmp(&b.line))
    });
    out.truncate(max);
    out
}

fn kind_of(sym: &Symbol) -> String {
    use crate::symbols::SymbolKind::*;
    match sym.kind {
        Function | Method => "fn",
        Class => "class",
        Struct => "struct",
        Enum => "enum",
        Trait => "trait",
        Const => "const",
        Module => "module",
    }
    .to_string()
}

/// Uma linha pontuada da busca lexical (F8.7).
#[derive(Debug, Clone, PartialEq)]
pub struct Hit {
    pub path: String,
    pub line: u32,
    pub score: f32,
    pub text: String,
}

/// Busca lexical **pontuada** (BM25 simplificado), com teto de bytes lidos.
///
/// Diferenca em relacao ao grep antigo:
/// - pontua: `tf` saturado (`tf * (k+1) / (tf + k)`) x IDF do termo;
/// - varre no maximo `max_files` arquivos (o indice pode ter milhares);
/// - devolve no maximo `max` linhas, **as mais bem pontuadas**, nao as primeiras
///   que apareceram no disco;
/// - o empate e' resolvido por `(path, line)` — a ordem do indice nao decide nada.
pub fn search_lines(
    index: &Index,
    terms: &[String],
    max: usize,
    max_files: usize,
) -> Vec<Hit> {
    search_lines_capped(index, terms, max, max_files, MAX_SCAN_BYTES)
}

/// Igual a [`search_lines`], com o teto de bytes explicito (facilita o teste do corte).
pub fn search_lines_capped(
    index: &Index,
    terms: &[String],
    max: usize,
    max_files: usize,
    max_bytes: usize,
) -> Vec<Hit> {
    if terms.is_empty() || max == 0 {
        return Vec::new();
    }
    const K: f32 = 1.2;
    let weights: Vec<f32> = terms.iter().map(|t| idf(index, t)).collect();
    let root = std::path::Path::new(&index.root);
    let mut hits: Vec<Hit> = Vec::new();
    // Arquivos-fonte primeiro: log/build nao interessam ao pedido de codigo.
    let mut files: Vec<&crate::index::IndexedFile> = index.files.iter().collect();
    files.sort_by(|a, b| b.symbols.len().cmp(&a.symbols.len()).then_with(|| a.path.cmp(&b.path)));
    let mut bytes_lidos = 0usize;
    for file in files.into_iter().take(max_files) {
        if bytes_lidos >= max_bytes {
            break;
        }
        let Ok(content) = std::fs::read_to_string(root.join(&file.path)) else {
            continue;
        };
        bytes_lidos += content.len();
        for (i, line) in content.lines().enumerate() {
            let low = line.to_lowercase();
            let mut score = 0.0f32;
            for (term, w) in terms.iter().zip(weights.iter()) {
                let tf = low.matches(term.as_str()).count() as f32;
                if tf > 0.0 {
                    score += (tf * (K + 1.0) / (tf + K)) * (0.5 + w);
                }
            }
            if score <= 0.0 {
                continue;
            }
            hits.push(Hit {
                path: file.path.clone(),
                line: (i + 1) as u32,
                score,
                text: line.trim().to_string(),
            });
        }
    }
    hits.sort_by(|a, b| {
        b.score
            .partial_cmp(&a.score)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.path.cmp(&b.path))
            .then_with(|| a.line.cmp(&b.line))
    });
    hits.truncate(max);
    hits
}

/// Fatias de orcamento por bloco da antecipacao (F8.7).
///
/// Antes: tudo era concatenado e `truncate_chars` cortava o **fim** — ou seja, quando
/// o orcamento estourava, morria justamente o bloco lexical (o mais valioso). Aqui
/// cada bloco tem a sua fatia e o corte e' dentro dele, nunca no bloco alheio.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Slices {
    pub map: usize,
    pub outline: usize,
    pub symbols: usize,
    pub impact: usize,
    pub lexical: usize,
}

/// Divide `budget` entre os blocos. O lexical tem a maior fatia: e' o que responde
/// "onde isso aparece no codigo", o resto e' navegacao.
pub fn slices(budget: usize) -> Slices {
    // Arredonda para baixo em cada fatia; a sobra vai para o lexical.
    let map = budget / 100 * 5;
    let outline = budget * 25 / 100;
    let symbols = budget * 25 / 100;
    let impact = budget * 15 / 100;
    let lexical = budget.saturating_sub(map + outline + symbols + impact);
    Slices {
        map,
        outline,
        symbols,
        impact,
        lexical,
    }
}

/// Agrupa linhas por arquivo para o bloco de impacto/simbolos nao repetir caminho.
pub fn group_by_file(items: &[Ranked]) -> BTreeMap<&str, Vec<&Ranked>> {
    let mut out: BTreeMap<&str, Vec<&Ranked>> = BTreeMap::new();
    for it in items {
        out.entry(it.path.as_str()).or_default().push(it);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::index::Index;

    fn temp(tag: &str, files: &[(&str, &str)]) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-rank-{tag}"));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        for (name, body) in files {
            std::fs::write(dir.join(name), body).unwrap();
        }
        dir
    }

    #[test]
    fn casamento_exato_vence_prefixo_e_contem() {
        assert!(name_match("retry", "retry") > name_match("retry", "retry_after"));
        assert!(name_match("retry", "retry_after") > name_match("retry", "meu_retry_x"));
        assert_eq!(name_match("retry", "outra_coisa"), 0.0);
    }

    #[test]
    fn idf_penaliza_termo_que_aparece_em_todo_arquivo() {
        let dir = temp(
            "idf",
            &[
                ("a.rs", "pub fn comum() {}\npub fn raro_unico() {}\n"),
                ("b.rs", "pub fn comum2() {}\n"),
                ("c.rs", "pub fn comum3() {}\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        assert!(
            idf(&idx, "raro_unico") > idf(&idx, "comum"),
            "termo raro tem de ter IDF maior"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn simbolo_certo_vem_primeiro_e_a_ordem_do_indice_nao_importa() {
        // O arquivo `zz.rs` (que entra por ultimo no indice) tem o nome exato.
        let dir = temp(
            "ordem",
            &[
                ("aa.rs", "pub fn rate_limit_retry_extra() {}\n"),
                ("mm.rs", "pub fn rate_limit() {}\n"),
                ("zz.rs", "pub fn rate_limit() {}\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);
        let terms = vec!["rate_limit".to_string()];
        let r = rank_symbols(&idx, &g, &terms, &[], 3);
        assert!(!r.is_empty(), "tem de rankear");
        assert!(
            r[0].name == "rate_limit",
            "o casamento exato tem de vir primeiro: {:?}",
            r.iter().map(|x| (&x.name, x.score)).collect::<Vec<_>>()
        );
        assert!(r[0].score >= r[r.len() - 1].score);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn skip_remove_o_que_ja_foi_entregue() {
        let dir = temp("skip", &[("a.rs", "pub fn alvo() {}\npub fn alvo_dois() {}\n")]);
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);
        let terms = vec!["alvo".to_string()];
        let todos = rank_symbols(&idx, &g, &terms, &[], 5);
        assert_eq!(todos.len(), 2, "{todos:?}");
        let resto = rank_symbols(&idx, &g, &terms, &["alvo".to_string()], 5);
        assert_eq!(resto.len(), 1, "{resto:?}");
        assert_eq!(resto[0].name, "alvo_dois");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// ADR-053 (F8.10): a varredura lexical para ao cruzar o teto de bytes. Sem isto
    /// um arquivo gigante no indice custava leitura inteira por pedido — com o teto, o
    /// ranking do que ja' foi lido continua valendo e o custo fica limitado.
    #[test]
    fn busca_lexical_para_no_teto_de_bytes() {
        let dir = temp(
            "teto",
            &[
                ("a_grande.rs", &format!("// alvo\n{}", "x".repeat(4_000))),
                ("z_pequeno.rs", "// alvo\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let terms = vec!["alvo".to_string()];

        // Teto de 1 byte: o primeiro arquivo ainda e' lido (o corte e' checado antes de
        // cada leitura, nao no meio dela) e a varredura para ali — o segundo nunca e'
        // aberto. Antes do teto, os dois eram lidos sempre.
        let cortado = search_lines_capped(&idx, &terms, 10, 10, 1);
        assert!(
            cortado.iter().all(|h| h.path == "a_grande.rs"),
            "com teto 1 o segundo arquivo nao pode ser lido: {cortado:?}"
        );

        // Teto folgado: os dois arquivos entram.
        let todos = search_lines_capped(&idx, &terms, 10, 10, 100_000);
        assert_eq!(todos.len(), 2, "{todos:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn busca_lexical_pontua_e_nao_para_na_primeira_linha() {
        let dir = temp(
            "lex",
            &[
                ("a.rs", "// retry\n// retry\n// retry\n"),
                ("b.rs", "fn usa() { retry_after(); }\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let hits = search_lines(&idx, &["retry".to_string()], 2, 10);
        assert!(!hits.is_empty());
        assert_eq!(hits.len(), 2, "teto de linhas respeitado: {hits:?}");
        // Pontuacao maior primeiro.
        assert!(hits[0].score >= hits[1].score);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn fatias_somam_o_orcamento_e_o_lexical_e_a_maior() {
        let s = slices(6_000);
        let total = s.map + s.outline + s.symbols + s.impact + s.lexical;
        assert!(total <= 6_000, "total={total}");
        assert!(total >= 5_900, "sobra demais: {total}");
        assert!(s.lexical >= s.outline && s.lexical >= s.symbols, "{s:?}");
    }
}
