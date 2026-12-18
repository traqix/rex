//! Extracao de simbolos de topo **sem dependencias**: um scanner de linhas por
//! linguagem (Python, Rust, JS/TS, Go, Java). Nao e um AST completo - e o suficiente
//! para outline e busca, e o ponto de extensao `SymbolExtractor` fica livre para
//! um crate futuro com parser real (ver PLAN.md F7.6).

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum SymbolKind {
    Function,
    Method,
    Class,
    Struct,
    Enum,
    Trait,
    Const,
    Module,
}

impl SymbolKind {
    /// Rotulo estavel do tipo (o mesmo que o `serde` grava no cache em disco).
    pub fn as_str(&self) -> &'static str {
        match self {
            SymbolKind::Function => "function",
            SymbolKind::Method => "method",
            SymbolKind::Class => "class",
            SymbolKind::Struct => "struct",
            SymbolKind::Enum => "enum",
            SymbolKind::Trait => "trait",
            SymbolKind::Const => "const",
            SymbolKind::Module => "module",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub enum Lang {
    Python,
    Rust,
    JsTs,
    Go,
    Java,
    Other,
}

impl Lang {
    /// Rotulo estavel da linguagem (`rust`, `python`, ...), o mesmo do painel.
    pub fn as_str(&self) -> &'static str {
        match self {
            Lang::Python => "python",
            Lang::Rust => "rust",
            Lang::JsTs => "js",
            Lang::Go => "go",
            Lang::Java => "java",
            Lang::Other => "outra",
        }
    }

    pub fn from_path(path: &str) -> Self {
        let ext = path.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
        match ext.as_str() {
            "py" => Lang::Python,
            "rs" => Lang::Rust,
            "js" | "jsx" | "ts" | "tsx" | "mjs" | "cjs" => Lang::JsTs,
            "go" => Lang::Go,
            "java" | "kt" => Lang::Java,
            _ => Lang::Other,
        }
    }

    pub fn name(&self) -> &'static str {
        match self {
            Lang::Python => "python",
            Lang::Rust => "rust",
            Lang::JsTs => "js",
            Lang::Go => "go",
            Lang::Java => "java",
            Lang::Other => "outro",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct Symbol {
    pub name: String,
    pub kind: SymbolKind,
    /// 1-based
    pub line: u32,
    /// 1-based, inclusivo
    pub end_line: u32,
    pub signature: String,
    pub doc: String,
}

/// Extensoes que o indice trata como fonte.
pub fn is_source_file(path: &str) -> bool {
    Lang::from_path(path) != Lang::Other
}

/// Ponto de extensao para um extrator com parser real (ADR-022).
///
/// `extract` devolve `None` quando nao consegue tratar o arquivo (ex.: o arquivo
/// nao faz parse) — nesse caso o chamador cai no scanner lexico.
pub trait SymbolExtractor: Send + Sync {
    /// Linguagens que este extrator cobre.
    fn langs(&self) -> &'static [Lang];
    fn extract(&self, path: &str, content: &str) -> Option<Vec<Symbol>>;
}

/// Extrator lexico (scanner de linhas) — o padrao de todas as linguagens.
pub struct Lexical;

impl SymbolExtractor for Lexical {
    fn langs(&self) -> &'static [Lang] {
        &[Lang::Python, Lang::Rust, Lang::JsTs, Lang::Go, Lang::Java]
    }

    fn extract(&self, path: &str, content: &str) -> Option<Vec<Symbol>> {
        Some(lexical_symbols(path, content))
    }
}

/// Extrator com AST real por linguagem (hoje: Rust, via `syn`, ADR-022).
fn ast_extractor(lang: Lang) -> Option<&'static dyn SymbolExtractor> {
    match lang {
        Lang::Rust => Some(&crate::ast::RustAst),
        Lang::Python => Some(&crate::pyast::PyAst),
        Lang::JsTs => Some(&crate::jsast::JsAst),
        Lang::Go | Lang::Java => Some(&crate::gojava::GoJavaAst),
        Lang::Other => None,
    }
}

/// Extrai os simbolos de topo do conteudo, com faixa de linhas.
///
/// Usa o AST quando ha um para a linguagem e cai no scanner lexico quando o
/// arquivo nao faz parse.
pub fn extract_symbols(path: &str, content: &str) -> Vec<Symbol> {
    extract_symbols_ex(path, content).0
}

/// Como `extract_symbols`, mas informa se os simbolos vieram de um AST real.
pub fn extract_symbols_ex(path: &str, content: &str) -> (Vec<Symbol>, bool) {
    let lang = Lang::from_path(path);
    if let Some(x) = ast_extractor(lang) {
        if let Some(syms) = x.extract(path, content) {
            return (syms, true);
        }
    }
    (lexical_symbols(path, content), false)
}

fn lexical_symbols(path: &str, content: &str) -> Vec<Symbol> {
    let lang = Lang::from_path(path);
    let lines: Vec<&str> = content.lines().collect();
    let mut out: Vec<Symbol> = Vec::new();
    for (i, raw) in lines.iter().enumerate() {
        let line = *raw;
        let trimmed = line.trim_start();
        let indent = line.len() - trimmed.len();
        if trimmed.is_empty() {
            continue;
        }
        let found = match lang {
            Lang::Python => py_symbol(trimmed, indent),
            Lang::Rust => rust_symbol(trimmed, indent),
            Lang::JsTs => js_symbol(trimmed, indent),
            Lang::Go => go_symbol(trimmed, indent),
            Lang::Java => java_symbol(trimmed, indent),
            Lang::Other => None,
        };
        if let Some((name, kind)) = found {
            let end_line = scan_block_end(&lines, i, lang);
            out.push(Symbol {
                name,
                kind,
                line: (i + 1) as u32,
                end_line: end_line as u32,
                signature: trimmed.trim_end().to_string(),
                doc: doc_line(&lines, i, lang),
            });
        }
    }
    out
}

fn py_symbol(t: &str, indent: usize) -> Option<(String, SymbolKind)> {
    if indent > 0 {
        if let Some(rest) = t.strip_prefix("def ") {
            return name_of(rest, '(').map(|n| (n, SymbolKind::Method));
        }
        return None;
    }
    if let Some(rest) = t.strip_prefix("def ") {
        return name_of(rest, '(').map(|n| (n, SymbolKind::Function));
    }
    if let Some(rest) = t.strip_prefix("async def ") {
        return name_of(rest, '(').map(|n| (n, SymbolKind::Function));
    }
    if let Some(rest) = t.strip_prefix("class ") {
        return name_of(rest, '(').map(|n| (n, SymbolKind::Class));
    }
    if t.starts_with("def ") {
        return None;
    }
    None
}

fn rust_symbol(t: &str, indent: usize) -> Option<(String, SymbolKind)> {
    let t = t
        .strip_prefix("pub ")
        .map(|r| r.strip_prefix("(crate) ").unwrap_or(r))
        .unwrap_or(t);
    let t = t.strip_prefix("pub ").unwrap_or(t);
    if let Some(rest) = t.strip_prefix("fn ") {
        let kind = if indent > 0 {
            SymbolKind::Method
        } else {
            SymbolKind::Function
        };
        return name_of(rest, '(').map(|n| (n, kind));
    }
    if let Some(rest) = t.strip_prefix("async fn ") {
        return name_of(rest, '(').map(|n| (n, SymbolKind::Function));
    }
    if let Some(rest) = t.strip_prefix("struct ") {
        return name_of(rest, ' ')
            .or_else(|| name_of(rest, '{'))
            .map(|n| (n, SymbolKind::Struct));
    }
    if let Some(rest) = t.strip_prefix("enum ") {
        return name_of(rest, ' ')
            .or_else(|| name_of(rest, '{'))
            .map(|n| (n, SymbolKind::Enum));
    }
    if let Some(rest) = t.strip_prefix("trait ") {
        return name_of(rest, ' ')
            .or_else(|| name_of(rest, '{'))
            .map(|n| (n, SymbolKind::Trait));
    }
    if let Some(rest) = t.strip_prefix("impl ") {
        let head = rest.split('{').next().unwrap_or(rest).trim();
        return Some((head.to_string(), SymbolKind::Module));
    }
    if let Some(rest) = t.strip_prefix("const ") {
        return name_of(rest, ':').map(|n| (n, SymbolKind::Const));
    }
    if let Some(rest) = t.strip_prefix("static ") {
        return name_of(rest, ':').map(|n| (n, SymbolKind::Const));
    }
    if let Some(rest) = t.strip_prefix("mod ") {
        return name_of(rest, ' ')
            .or_else(|| name_of(rest, '{'))
            .map(|n| (n, SymbolKind::Module));
    }
    None
}

fn js_symbol(t: &str, indent: usize) -> Option<(String, SymbolKind)> {
    let t = t.strip_prefix("export ").map(str::trim_start).unwrap_or(t);
    let t = t.strip_prefix("async ").map(str::trim_start).unwrap_or(t);
    if let Some(rest) = t.strip_prefix("function ") {
        return name_of(rest, '(').map(|n| (n, SymbolKind::Function));
    }
    if let Some(rest) = t.strip_prefix("class ") {
        return name_of(rest, ' ')
            .or_else(|| name_of(rest, '{'))
            .map(|n| (n, SymbolKind::Class));
    }
    if let Some(rest) = t.strip_prefix("const ") {
        let name = rest.split(['=', ':']).next()?.trim();
        if rest.contains("=>") || rest.contains("function") {
            return if name.is_empty() {
                None
            } else {
                Some((
                    name.to_string(),
                    if indent > 0 {
                        SymbolKind::Function
                    } else {
                        SymbolKind::Const
                    },
                ))
            };
        }
        return if name.is_empty() {
            None
        } else {
            Some((name.to_string(), SymbolKind::Const))
        };
    }
    None
}

fn go_symbol(t: &str, _indent: usize) -> Option<(String, SymbolKind)> {
    if let Some(rest) = t.strip_prefix("func ") {
        let rest = rest.trim_start();
        if let Some(after) = rest.strip_prefix('(') {
            let recv = after.split(')').nth(1).unwrap_or("").trim_start();
            return name_of(recv, '(').map(|n| (n, SymbolKind::Method));
        }
        return name_of(rest, '(').map(|n| (n, SymbolKind::Function));
    }
    if let Some(rest) = t.strip_prefix("type ") {
        let name = rest.split_whitespace().next()?;
        let kind = if rest.contains("struct") {
            SymbolKind::Struct
        } else {
            SymbolKind::Trait
        };
        return Some((name.to_string(), kind));
    }
    None
}

fn java_symbol(t: &str, _indent: usize) -> Option<(String, SymbolKind)> {
    for (kw, kind) in [
        ("class ", SymbolKind::Class),
        ("interface ", SymbolKind::Trait),
        ("enum ", SymbolKind::Enum),
    ] {
        if let Some(rest) = t.strip_prefix(kw) {
            return name_of(rest, ' ')
                .or_else(|| name_of(rest, '{'))
                .map(|n| (n, kind));
        }
    }
    None
}

fn name_of(rest: &str, stop: char) -> Option<String> {
    let head: String = rest.chars().take_while(|c| *c != stop).collect();
    let name = head
        .trim()
        .split_whitespace()
        .next()
        .unwrap_or("")
        .trim()
        .trim_end_matches(|c: char| c == ':' || c == '{' || c == ';' || c == ',');
    if name.is_empty()
        || !name.chars().next().unwrap().is_alphabetic() && name.chars().next().unwrap() != '_'
    {
        return None;
    }
    Some(name.to_string())
}

/// Fim do bloco: em Python a indentacao; nas demais, o fechamento de chaves.
fn scan_block_end(lines: &[&str], start: usize, lang: Lang) -> usize {
    if lang == Lang::Python {
        let base = lines[start].len() - lines[start].trim_start().len();
        let mut last = start + 1;
        for (i, line) in lines.iter().enumerate().skip(start + 1) {
            let trimmed = line.trim_start();
            if trimmed.is_empty() {
                continue;
            }
            let indent = line.len() - trimmed.len();
            if indent <= base {
                break;
            }
            last = i + 1;
        }
        return last;
    }
    let mut depth: i32 = 0;
    let mut opened = false;
    for (i, line) in lines.iter().enumerate().skip(start) {
        for ch in line.chars() {
            if ch == '{' {
                depth += 1;
                opened = true;
            } else if ch == '}' {
                depth -= 1;
            }
        }
        if opened && depth <= 0 {
            return i + 1;
        }
    }
    start + 1
}

/// Linha de documentacao imediatamente acima (ou abaixo, em Python).
fn doc_line(lines: &[&str], idx: usize, lang: Lang) -> String {
    if lang == Lang::Python {
        if let Some(next) = lines.get(idx + 1) {
            let t = next.trim();
            if t.starts_with("\"\"\"") || t.starts_with("'''") {
                return t.trim_matches(|c| c == '"' || c == '\'').trim().to_string();
            }
        }
    }
    let mut d = String::new();
    let mut i = idx;
    while i > 0 {
        let prev = lines[i - 1].trim();
        if let Some(rest) = prev.strip_prefix("///") {
            d = format!("{} {}", rest.trim(), d);
            i -= 1;
            continue;
        }
        if let Some(rest) = prev.strip_prefix("//").or_else(|| prev.strip_prefix("#")) {
            d = format!("{} {}", rest.trim(), d);
            i -= 1;
            continue;
        }
        break;
    }
    d.trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_pega_funcao_classe_e_metodo() {
        let src = "\"\"\"mod\"\"\"\n\nclass Foo:\n    def bar(self) -> int:\n        return 1\n\ndef topo():\n    pass\n";
        let syms = extract_symbols("a.py", src);
        let names: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(names, vec!["Foo", "bar", "topo"]);
        assert_eq!(syms[0].kind, SymbolKind::Class);
        assert_eq!(syms[1].kind, SymbolKind::Method);
        assert_eq!(syms[2].kind, SymbolKind::Function);
        assert_eq!(syms[2].line, 7);
    }

    #[test]
    fn rust_pega_pub_fn_struct_enum_trait() {
        let src = "pub fn alpha() -> i32 {\n    1\n}\n\npub struct Beta {\n    x: i32,\n}\n\npub enum Gamma { A }\n";
        let syms = extract_symbols("x.rs", src);
        let names: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(names, vec!["alpha", "Beta", "Gamma"]);
        assert_eq!(syms[0].end_line, 3);
        assert_eq!(syms[1].kind, SymbolKind::Struct);
    }

    #[test]
    fn rust_doc_comentario_vem_junto() {
        let src = "/// explica\nfn foo() {}\n";
        let syms = extract_symbols("x.rs", src);
        assert_eq!(syms[0].doc, "explica");
    }

    #[test]
    fn arquivo_desconhecido_nao_e_fonte() {
        assert!(!is_source_file("logo.png"));
        assert!(is_source_file("a.ts"));
    }
}
