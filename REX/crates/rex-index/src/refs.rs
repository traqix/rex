//! Grafo de referencias: **quem usa quem** (ADR-020).
//!
//! O indice guarda o que *existe* (simbolos com faixa de linhas). Este modulo guarda
//! quem usa o que, para responder "mudei `X`, quem quebra?" sem varrer o disco de novo.
//!
//! A extracao e **lexica** e acontece no mesmo passe do parsing (vai junto no cache):
//! - strings e comentarios sao pulados (senao `fire` dentro de uma string viraria
//!   referencia - o mesmo erro que ja corrigimos na busca de texto);
//! - so entram posicoes de **chamada** (`nome(`) ou **qualificada** (`.nome`, `::nome`,
//!   `->nome`, `Nome::`) - declaracao (`fn nome`, `struct nome`) nao e uso;
//! - a comparacao e sempre por **identificador inteiro**: `retry_after` nunca casa `retry`.

use std::collections::{BTreeMap, BTreeSet};

use crate::index::Index;
use crate::symbols::Lang;

/// Teto de referencias guardadas por arquivo (limita o cache em disco).
pub const MAX_REFS_PER_FILE: usize = 400;
/// Profundidade padrao do impacto (`--depth` da CLI).
pub const DEFAULT_IMPACT_DEPTH: usize = 2;

/// Uma ocorrencia de uso de um identificador num arquivo.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, serde::Serialize, serde::Deserialize)]
pub struct FileRef {
    pub name: String,
    /// 1-based
    pub line: u32,
    /// `true` quando e chamada (`name(`); `false` quando so qualificada (`.name`).
    pub call: bool,
}

/// Um local de uso de um simbolo.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, serde::Serialize)]
pub struct Site {
    pub path: String,
    pub line: u32,
    pub call: bool,
}

/// Onde um simbolo e declarado.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, serde::Serialize)]
pub struct Decl {
    pub path: String,
    pub line: u32,
    pub end_line: u32,
}

/// Um arquivo afetado, com a distancia a partir do simbolo consultado.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, serde::Serialize)]
pub struct ImpactFile {
    pub path: String,
    /// 1 = referencia direta; 2 = usuario da referencia direta; ...
    pub depth: usize,
}

/// Resultado de "mudei este simbolo, o que quebra".
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Serialize)]
pub struct Impact {
    pub symbol: String,
    pub files: Vec<ImpactFile>,
    /// Simbolos declarados nos arquivos afetados (mais o proprio consultado).
    pub symbols: Vec<String>,
    pub max_depth: usize,
}

// ---------------------------------------------------------------------------
// Lexer: identificadores + pontuacao, com strings e comentarios fora
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, PartialEq, Eq)]
enum Tok {
    Ident(String),
    Punct(String),
}

fn next_char(chars: &[char], i: usize) -> Option<char> {
    chars.get(i + 1).copied()
}

fn eol(chars: &[char], i: usize) -> usize {
    let mut j = i;
    while j < chars.len() && chars[j] != '\n' {
        j += 1;
    }
    j
}

/// Pula um literal de string/char a partir do `quote` em `i`.
/// Devolve o indice seguinte e quantas linhas foram consumidas.
fn skip_string(chars: &[char], i: usize, quote: char) -> (usize, u32) {
    let mut j = i + 1;
    let mut lines = 0u32;
    while j < chars.len() {
        let c = chars[j];
        if c == '\n' {
            lines += 1;
            // Literal de uma linha que nao fechou (docstring `'''`, aspas soltas):
            // para no fim da linha em vez de engolir o arquivo inteiro.
            if quote != '`' {
                return (j, lines);
            }
        }
        if c == '\\' && quote != '`' {
            j += 2;
            continue;
        }
        if c == quote {
            return (j + 1, lines);
        }
        j += 1;
    }
    (chars.len(), lines)
}

/// `'a` / `'static` (Rust) e um tempo de vida, nao um literal.
fn is_lifetime(chars: &[char], i: usize) -> bool {
    match next_char(chars, i) {
        Some(c) if c.is_alphabetic() || c == '_' => {
            let mut j = i + 1;
            while j < chars.len() && (chars[j].is_alphanumeric() || chars[j] == '_') {
                j += 1;
            }
            chars.get(j).copied() != Some('\'')
        }
        _ => false,
    }
}

fn tokens(content: &str, lang: Lang) -> Vec<(u32, Tok)> {
    let chars: Vec<char> = content.chars().collect();
    let mut out: Vec<(u32, Tok)> = Vec::new();
    let mut i = 0usize;
    let mut line = 1u32;
    while i < chars.len() {
        let c = chars[i];
        if c == '\n' {
            line += 1;
            i += 1;
            continue;
        }
        if c.is_whitespace() {
            i += 1;
            continue;
        }
        // comentario de linha
        if c == '/' && next_char(&chars, i) == Some('/') {
            i = eol(&chars, i);
            continue;
        }
        if c == '#' && lang == Lang::Python {
            i = eol(&chars, i);
            continue;
        }
        // comentario de bloco
        if c == '/' && next_char(&chars, i) == Some('*') {
            i += 2;
            while i < chars.len() {
                if chars[i] == '\n' {
                    line += 1;
                }
                if chars[i] == '*' && next_char(&chars, i) == Some('/') {
                    i += 2;
                    break;
                }
                i += 1;
            }
            continue;
        }
        // literais
        if c == '"' || (c == '\'' && (lang != Lang::Rust || !is_lifetime(&chars, i))) || c == '`' {
            let (j, lines) = skip_string(&chars, i, c);
            line += lines;
            i = j;
            continue;
        }
        if c == '\'' {
            // tempo de vida Rust: so o apóstrofo e ruido
            i += 1;
            continue;
        }
        if c.is_alphabetic() || c == '_' {
            let start = i;
            while i < chars.len() && (chars[i].is_alphanumeric() || chars[i] == '_') {
                i += 1;
            }
            out.push((line, Tok::Ident(chars[start..i].iter().collect())));
            continue;
        }
        if c.is_ascii_digit() {
            while i < chars.len() && (chars[i].is_alphanumeric() || chars[i] == '_') {
                i += 1;
            }
            continue;
        }
        // pontuacao: dois caracteres primeiro (`::`, `->`, `=>`)
        if let Some(n) = next_char(&chars, i) {
            let two: String = [c, n].iter().collect();
            if two == "::" || two == "->" || two == "=>" {
                out.push((line, Tok::Punct(two)));
                i += 2;
                continue;
            }
        }
        out.push((line, Tok::Punct(c.to_string())));
        i += 1;
    }
    out
}

/// Palavras que **declaram** o identificador seguinte.
fn is_decl_keyword(s: &str) -> bool {
    matches!(
        s,
        "fn" | "def"
            | "function"
            | "struct"
            | "enum"
            | "trait"
            | "class"
            | "interface"
            | "mod"
            | "const"
            | "static"
            | "let"
            | "var"
            | "type"
            | "package"
    )
}

/// Palavras-chave que nunca sao referencia a simbolo do projeto.
fn is_keyword(s: &str) -> bool {
    matches!(
        s,
        "if" | "else"
            | "elif"
            | "while"
            | "for"
            | "match"
            | "return"
            | "loop"
            | "in"
            | "as"
            | "mut"
            | "pub"
            | "use"
            | "fn"
            | "struct"
            | "enum"
            | "trait"
            | "impl"
            | "where"
            | "unsafe"
            | "async"
            | "await"
            | "move"
            | "ref"
            | "dyn"
            | "type"
            | "const"
            | "static"
            | "extern"
            | "crate"
            | "super"
            | "self"
            | "Self"
            | "true"
            | "false"
            | "None"
            | "and"
            | "or"
            | "not"
            | "try"
            | "except"
            | "finally"
            | "with"
            | "yield"
            | "lambda"
            | "pass"
            | "raise"
            | "import"
            | "from"
            | "class"
            | "def"
            | "global"
            | "nonlocal"
            | "assert"
            | "del"
            | "is"
            | "True"
            | "False"
            | "function"
            | "var"
            | "this"
            | "switch"
            | "case"
            | "break"
            | "continue"
            | "do"
            | "throw"
            | "catch"
            | "typeof"
            | "instanceof"
            | "void"
            | "delete"
            | "export"
            | "default"
            | "extends"
            | "null"
            | "undefined"
            | "func"
            | "chan"
            | "defer"
            | "select"
            | "range"
    )
}

/// Extrai as referencias (chamadas e acessos qualificados) de um arquivo-fonte.
///
/// Declaracoes ficam de fora: `fn foo` declara, `foo(` usa.
pub fn extract_refs(path: &str, content: &str) -> Vec<FileRef> {
    let lang = Lang::from_path(path);
    // Python tem AST (ADR-024): chamada/acesso vem do parser, nao de heuristica
    // de forma. Se o arquivo nao fizer parse, cai no scanner lexico abaixo.
    if lang == Lang::Python {
        if let Some(refs) = crate::pyast::refs(path, content) {
            return refs;
        }
    }
    // Rust tambem tem AST (ADR-024): `syn::visit` da chamada/metodo/campo de verdade.
    if lang == Lang::Rust {
        if let Some(refs) = crate::ast::refs(path, content) {
            return refs;
        }
    }
    // Go e Java tambem tem AST (ADR-033).

    if lang == Lang::Go || lang == Lang::Java {
        if let Some(refs) = crate::gojava::refs(path, content) {
            return refs;
        }
    }

    // JS/TS tambem tem AST (ADR-032): `tree-sitter` da chamada/acesso de verdade.
    if lang == Lang::JsTs {
        if let Some(refs) = crate::jsast::refs(path, content) {
            return refs;
        }
    }
    let toks = tokens(content, lang);
    let mut out: Vec<FileRef> = Vec::new();
    let mut seen: BTreeSet<(String, u32)> = BTreeSet::new();
    for idx in 0..toks.len() {
        let (line, tok) = &toks[idx];
        let Tok::Ident(name) = tok else { continue };
        // declaracao: o token imediatamente anterior e uma palavra-chave de declaracao
        let is_decl = idx > 0 && matches!(&toks[idx - 1].1, Tok::Ident(k) if is_decl_keyword(k));
        if is_decl || is_keyword(name) {
            continue;
        }
        let next = toks.get(idx + 1).map(|t| &t.1);
        let prev = idx.checked_sub(1).map(|p| &toks[p].1);
        let called = matches!(next, Some(Tok::Punct(p)) if p == "(");
        let qualified = matches!(prev, Some(Tok::Punct(p)) if p == "." || p == "::" || p == "->")
            || matches!(next, Some(Tok::Punct(p)) if p == "::");
        if !called && !qualified {
            continue;
        }
        if seen.insert((name.clone(), *line)) {
            out.push(FileRef {
                name: name.clone(),
                line: *line,
                call: called,
            });
            if out.len() >= MAX_REFS_PER_FILE {
                break;
            }
        }
    }
    out
}

// ---------------------------------------------------------------------------
// Grafo
// ---------------------------------------------------------------------------

/// Grafo de referencias construido a partir do indice (em memoria, sem disco).
#[derive(Debug, Clone, Default)]
pub struct RefGraph {
    /// simbolo -> onde e declarado
    decls: BTreeMap<String, Vec<Decl>>,
    /// simbolo -> onde e usado
    uses: BTreeMap<String, Vec<Site>>,
    /// arquivo -> referencias do proprio arquivo (para `callees`)
    by_file: BTreeMap<String, Vec<FileRef>>,
    /// arquivo -> simbolos que ele declara
    file_symbols: BTreeMap<String, Vec<String>>,
}

impl RefGraph {
    /// Constroi o grafo a partir do indice. Custo: linear no numero de referencias
    /// guardadas (as que nao sao simbolo conhecido nem entram).
    pub fn build(index: &Index) -> Self {
        let mut g = RefGraph::default();
        for f in &index.files {
            let entry = g.file_symbols.entry(f.path.clone()).or_default();
            for s in &f.symbols {
                g.decls.entry(s.name.clone()).or_default().push(Decl {
                    path: f.path.clone(),
                    line: s.line,
                    end_line: s.end_line,
                });
                entry.push(s.name.clone());
            }
        }
        for f in &index.files {
            let mut local: Vec<FileRef> = Vec::new();
            for r in &f.refs {
                if !g.decls.contains_key(&r.name) {
                    continue;
                }
                // A propria linha de declaracao nao conta como uso (quando nao e chamada).
                let on_decl = g
                    .decls
                    .get(&r.name)
                    .is_some_and(|ds| ds.iter().any(|d| d.path == f.path && d.line == r.line));
                if on_decl && !r.call {
                    continue;
                }
                g.uses.entry(r.name.clone()).or_default().push(Site {
                    path: f.path.clone(),
                    line: r.line,
                    call: r.call,
                });
                local.push(r.clone());
            }
            g.by_file.insert(f.path.clone(), local);
        }
        for sites in g.uses.values_mut() {
            sites.sort_by(|a, b| (&a.path, a.line, a.call).cmp(&(&b.path, b.line, b.call)));
            sites.dedup();
        }
        g
    }

    /// Quem usa `name` (fora da propria declaracao).
    pub fn referencers(&self, name: &str) -> Vec<Site> {
        self.uses.get(name).cloned().unwrap_or_default()
    }

    /// O que o corpo de `name` chama: nomes usados dentro da faixa de linhas dele.
    pub fn callees(&self, name: &str) -> Vec<String> {
        let mut out: BTreeSet<String> = BTreeSet::new();
        for d in self.decls.get(name).into_iter().flatten() {
            for r in self.by_file.get(&d.path).into_iter().flatten() {
                if r.line >= d.line && r.line <= d.end_line && r.name != name {
                    out.insert(r.name.clone());
                }
            }
        }
        out.into_iter().collect()
    }

    /// Nomes do papel (F7.26, ADR-043): quem ele chama e quem o usa.
    ///
    /// Lista **completa** ou vazia. Acima de `MAX_NAMED_ROLE` nomes o lado proprio volta
    /// vazio e o texto cai na contagem de [`RefGraph::role`]. Do lado de "usado por", um
    /// site que nao cai dentro de simbolo nenhum (codigo de topo, `use`) tambem derruba
    /// para a contagem: lista pela metade e pior pista que o numero.
    pub fn role_names(&self, name: &str) -> (Vec<String>, Vec<String>) {
        use rex_core::structure::MAX_NAMED_ROLE;
        let callees = self.callees(name);
        let callees = if callees.is_empty() || callees.len() > MAX_NAMED_ROLE {
            Vec::new()
        } else {
            callees
        };
        let sites = self.referencers(name);
        let callers: Vec<String> = if sites.is_empty() || sites.len() > MAX_NAMED_ROLE {
            Vec::new()
        } else {
            let mut out: Vec<String> = Vec::new();
            let mut completo = true;
            for s in &sites {
                match self.caller_owner(&s.path, s.line) {
                    Some(owner) => {
                        if !out.contains(&owner) {
                            out.push(owner);
                        }
                    }
                    None => {
                        completo = false;
                        break;
                    }
                }
            }
            if completo {
                out
            } else {
                Vec::new()
            }
        };
        (callees, callers)
    }

    /// Simbolo do proprio arquivo que **contem** a linha do uso.
    ///
    /// `None` = uso fora de qualquer simbolo (codigo de topo, `use`): o chamador entao
    /// desiste da lista de nomes. Em simbolo aninhado vence o de menor faixa (o mais
    /// interno), que e quem de fato executa a chamada.
    fn caller_owner(&self, path: &str, line: u32) -> Option<String> {
        let nomes = self.file_symbols.get(path)?;
        let mut best: Option<(u32, String)> = None;
        for n in nomes {
            for d in self.decls.get(n).into_iter().flatten() {
                if d.path == path && line >= d.line && line <= d.end_line {
                    let span = d.end_line.saturating_sub(d.line);
                    let melhor = match &best {
                        None => true,
                        Some((s, _)) => span < *s,
                    };
                    if melhor {
                        best = Some((span, n.clone()));
                    }
                }
            }
        }
        best.map(|(_, n)| n)
    }

    /// Papel do simbolo no grafo: `(chama, usado por)` (ADR-039).
    ///
    /// `chama` = quantos simbolos distintos do projeto o corpo dele chama;
    /// `usado por` = quantos sites o referenciam (fora da propria declaracao).
    ///
    /// E o que a compactacao usa para o stub dizer o *papel* do simbolo, nao so o
    /// nome e a linha: quem le o resumo sabe se aquela funcao e folha (nao chama
    /// ninguem) ou hub (usada por muitos) antes de decidir se relê.
    pub fn role(&self, name: &str) -> (u32, u32) {
        (
            self.callees(name).len() as u32,
            self.referencers(name).len() as u32,
        )
    }

    /// Usos, em **outros** arquivos, de simbolos declarados em `rel`.
    pub fn callers_of_file(&self, rel: &str) -> Vec<(String, Site)> {
        let mut out: Vec<(String, Site)> = Vec::new();
        for (name, sites) in &self.uses {
            let declared_here = self
                .decls
                .get(name)
                .is_some_and(|ds| ds.iter().any(|d| d.path == rel));
            if !declared_here {
                continue;
            }
            for s in sites {
                if s.path != rel {
                    out.push((name.clone(), s.clone()));
                }
            }
        }
        out.sort_by(|a, b| (&a.1.path, a.1.line, &a.0).cmp(&(&b.1.path, b.1.line, &b.0)));
        out
    }

    /// Impacto de mexer em `symbol`, ate `depth` saltos.
    ///
    /// nivel 1 = arquivos que referenciam o simbolo; nivel 2 = arquivos que referenciam
    /// simbolos declarados nos arquivos do nivel 1; ...
    pub fn impact(&self, symbol: &str, depth: usize) -> Impact {
        let mut impact = Impact {
            symbol: symbol.to_string(),
            ..Default::default()
        };
        let mut seen: BTreeSet<String> = BTreeSet::new();
        for d in self.decls.get(symbol).into_iter().flatten() {
            seen.insert(d.path.clone());
        }
        let mut frontier: Vec<String> = vec![symbol.to_string()];
        for level in 1..=depth {
            let mut new_files: BTreeSet<String> = BTreeSet::new();
            for sym in &frontier {
                for site in self.uses.get(sym).into_iter().flatten() {
                    if !seen.contains(&site.path) {
                        new_files.insert(site.path.clone());
                    }
                }
            }
            if new_files.is_empty() {
                break;
            }
            let mut next: Vec<String> = Vec::new();
            for f in &new_files {
                seen.insert(f.clone());
                impact.files.push(ImpactFile {
                    path: f.clone(),
                    depth: level,
                });
                for sym in self.file_symbols.get(f).into_iter().flatten() {
                    if !next.contains(sym) {
                        next.push(sym.clone());
                    }
                }
            }
            impact.max_depth = level;
            frontier = next;
        }
        let mut symbols: BTreeSet<String> = BTreeSet::new();
        symbols.insert(symbol.to_string());
        for f in &seen {
            for sym in self.file_symbols.get(f).into_iter().flatten() {
                symbols.insert(sym.clone());
            }
        }
        impact.symbols = symbols.into_iter().collect();
        impact
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::index::Index;

    fn temp(tag: &str, files: &[(&str, &str)]) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-refs-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        for (path, body) in files {
            let p = dir.join(path);
            if let Some(parent) = p.parent() {
                std::fs::create_dir_all(parent).unwrap();
            }
            std::fs::write(p, body).unwrap();
        }
        dir
    }

    #[test]
    fn pula_string_e_comentario() {
        let src = "// foo()\n/* foo() */\nconst S: &str = \"foo()\";\nfn real() {}\n";
        let refs = extract_refs("a.rs", src);
        assert!(
            refs.is_empty(),
            "nada de comentario/string pode virar referencia: {refs:?}"
        );
    }

    #[test]
    fn declaracao_nao_e_referencia() {
        let refs = extract_refs("a.rs", "pub fn foo() {}\npub struct Bar {}\n");
        assert!(
            refs.iter().all(|r| r.name != "foo" && r.name != "Bar"),
            "declaracao nao e uso: {refs:?}"
        );
    }

    #[test]
    fn chamada_e_acesso_qualificado_contam() {
        let src = "fn a() { p.foo(); Foo::new(); bar(); }\n";
        let refs = extract_refs("a.rs", src);
        let nomes: Vec<&str> = refs.iter().map(|r| r.name.as_str()).collect();
        assert!(nomes.contains(&"foo"), "acesso qualificado p.foo: {refs:?}");
        assert!(
            nomes.contains(&"Foo"),
            "caminho qualificado Foo::new: {refs:?}"
        );
        assert!(nomes.contains(&"new"), "{refs:?}");
        assert!(nomes.contains(&"bar"), "chamada bar(): {refs:?}");
        let bar = refs.iter().find(|r| r.name == "bar").unwrap();
        assert!(bar.call, "bar() e chamada");
    }

    #[test]
    fn retry_after_nao_casa_com_retry() {
        let dir = temp(
            "fronteira",
            &[
                ("a.rs", "pub fn retry() {}\npub fn retry_after() {}\n"),
                ("b.rs", "pub fn usa() { retry_after(); }\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);
        assert!(
            g.referencers("retry").is_empty(),
            "comparacao e por identificador inteiro"
        );
        let sites = g.referencers("retry_after");
        assert_eq!(sites.len(), 1, "{sites:?}");
        assert_eq!(sites[0].path, "b.rs");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn referencers_e_callees() {
        let dir = temp(
            "grafo",
            &[
                ("a.rs", "pub fn alvo() {}\n"),
                ("b.rs", "pub fn chama() { alvo(); }\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);
        assert_eq!(g.referencers("alvo").len(), 1);
        let callees = g.callees("chama");
        assert_eq!(callees, vec!["alvo".to_string()]);
        let callers = g.callers_of_file("a.rs");
        assert_eq!(callers.len(), 1);
        assert_eq!(callers[0].0, "alvo");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn ciclo_nao_estoura() {
        let dir = temp(
            "ciclo",
            &[
                ("a.rs", "pub fn um() { dois(); }\n"),
                ("b.rs", "pub fn dois() { um(); }\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);
        let imp = g.impact("um", 3);
        assert_eq!(
            imp.max_depth, 1,
            "o ciclo volta ao arquivo ja visto: {imp:?}"
        );
        assert_eq!(imp.files.len(), 1);
        assert_eq!(imp.files[0].path, "b.rs");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn impacto_transitivo_com_profundidade() {
        let dir = temp(
            "transitivo",
            &[
                ("a.rs", "pub fn raiz() {}\n"),
                ("b.rs", "pub fn meio() { raiz(); }\n"),
                ("c.rs", "pub fn fim() { meio(); }\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);
        let imp = g.impact("raiz", 2);
        assert_eq!(imp.max_depth, 2, "{imp:?}");
        let por = |p: &str| imp.files.iter().find(|f| f.path == p).map(|f| f.depth);
        assert_eq!(por("b.rs"), Some(1), "{imp:?}");
        assert_eq!(por("c.rs"), Some(2), "{imp:?}");
        assert!(imp.symbols.contains(&"raiz".to_string()));
        let fundo = g.impact("raiz", 1);
        assert_eq!(
            fundo.files.len(),
            1,
            "profundidade 1 nao alcanca c.rs: {fundo:?}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn refs_atravessam_o_cache_em_disco() {
        let dir = temp(
            "cache",
            &[("a.rs", "pub fn alvo() {}\npub fn usa() { alvo(); }\n")],
        );
        let (idx, _d, cache) = Index::build_with_cache(&dir, None);
        assert!(
            !idx.file("a.rs").unwrap().refs.is_empty(),
            "refs saem do parse"
        );
        let (idx2, d2, _) = Index::build_with_cache(&dir, Some(&cache));
        assert_eq!(d2.parsed, 0, "veio do cache: {d2:?}");
        assert_eq!(
            idx2.file("a.rs").unwrap().refs,
            idx.file("a.rs").unwrap().refs,
            "refs sobrevivem ao cache"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn python_e_js_tambem_geram_referencias() {
        let py = "class Foo:\n    def bar(self):\n        return baz()\n";
        let refs = extract_refs("a.py", py);
        let nomes: Vec<&str> = refs.iter().map(|r| r.name.as_str()).collect();
        assert!(nomes.contains(&"baz"), "chamada em python: {refs:?}");
        assert!(!nomes.contains(&"Foo"), "class Foo e declaracao: {refs:?}");
        let js = "function a() { return b(); }\nconst c = a();\n";
        let refs = extract_refs("a.js", js);
        let nomes: Vec<&str> = refs.iter().map(|r| r.name.as_str()).collect();
        assert!(nomes.contains(&"b") && nomes.contains(&"a"), "js: {refs:?}");
    }

    #[test]
    fn papel_do_simbolo_conta_chamadas_e_usos() {
        let dir = temp(
            "papel",
            &[
                (
                    "a.rs",
                    "pub fn folha() -> u32 { 1 }\npub fn meio() { folha(); }\n",
                ),
                (
                    "b.rs",
                    "pub fn usa() { meio(); }\npub fn usa2() { meio(); }\n",
                ),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);

        // `folha` nao chama ninguem do projeto e e usada por um site.
        assert_eq!(g.role("folha"), (0, 1), "folha e folha: {g:?}");
        // `meio` chama `folha` e e usada por dois sites (dois arquivos/linhas).
        assert_eq!(g.role("meio"), (1, 2), "meio e hub: {g:?}");
        // Simbolo desconhecido: zero dos dois lados (o stub nao inventa papel).
        assert_eq!(g.role("nao_existe"), (0, 0));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn papel_em_nomes_quando_sao_poucos() {
        let dir = temp(
            "nomes",
            &[
                (
                    "a.rs",
                    "pub fn folha() -> u32 { 1 }\npub fn meio() { folha(); }\n",
                ),
                ("b.rs", "pub fn usa() { meio(); }\n"),
            ],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);

        // `meio` chama um so e e usada por um so: os dois lados saem com nome.
        let (chama, usado) = g.role_names("meio");
        assert_eq!(chama, vec!["folha".to_string()], "{g:?}");
        assert_eq!(usado, vec!["usa".to_string()], "{g:?}");
        // `folha` nao chama ninguem: so o lado de "usado por" tem nome.
        let (chama, usado) = g.role_names("folha");
        assert!(chama.is_empty(), "{g:?}");
        assert_eq!(usado, vec!["meio".to_string()], "{g:?}");
        // Desconhecido: nada dos dois lados.
        assert_eq!(g.role_names("nao_existe"), (Vec::new(), Vec::new()));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn papel_cai_na_contagem_acima_do_teto() {
        // `hub` chama MAX_NAMED_ROLE + 1 simbolos: lista pela metade seria pior pista
        // que o numero, entao o lado volta vazio e o texto usa `role()`.
        let n = rex_core::structure::MAX_NAMED_ROLE + 1;
        let mut a = String::from("pub fn hub() {\n");
        for i in 0..n {
            a.push_str(&format!("    alvo{i}();\n"));
        }
        a.push_str("}\n");
        for i in 0..n {
            a.push_str(&format!("pub fn alvo{i}() {{}}\n"));
        }
        let dir = temp(
            "teto",
            &[("a.rs", &a), ("b.rs", "pub fn usa() { hub(); }\n")],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);
        let (chama, usado) = g.role_names("hub");
        assert!(chama.is_empty(), "acima do teto nao lista nomes: {g:?}");
        assert_eq!(
            usado,
            vec!["usa".to_string()],
            "um chamador so ainda tem nome"
        );
        assert_eq!(
            g.role("hub"),
            (n as u32, 1),
            "a contagem e a verdade: {g:?}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn uso_fora_de_simbolo_derruba_a_lista_de_chamadores() {
        // `b.py` chama `meio()` no nivel do modulo: o site existe, mas nao cai dentro
        // de simbolo nenhum - a lista ficaria incompleta, entao volta vazia.
        let dir = temp(
            "topo",
            &[("a.rs", "pub fn meio() {}\n"), ("b.py", "meio()\n")],
        );
        let idx = Index::build(&dir).unwrap();
        let g = RefGraph::build(&idx);
        let (_, usado) = g.role_names("meio");
        assert!(usado.is_empty(), "site sem dono derruba a lista: {g:?}");
        assert_eq!(g.role("meio"), (0, 1), "o numero continua valendo: {g:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
