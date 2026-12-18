//! AST real do Python (ADR-024): `rustpython-parser` atras do `SymbolExtractor`
//! e da extracao de referencias.
//!
//! O scanner lexico (`symbols.rs`) acertava `def`/`class` por indentacao e
//! `refs.rs` chutava "uso" por forma (`nome(` / `.nome`). Com o parser:
//!
//! - **metodo vs funcao** sai do AST (quem esta no corpo de uma `class`), nao da
//!   indentacao — `def` aninhada dentro de outra funcao nao polui mais o outline;
//! - **docstring** vem do primeiro `Expr(Constant(Str))` do corpo, nao de uma
//!   heuristica de `"""` na linha seguinte;
//! - **linha e fim exatos** pelo `range` de cada no;
//! - **referencia e chamada de verdade**: `baz()` e `obj.qux()` contam; acesso a
//!   campo e nome solto nao.
//!
//! Nao fazer parse (arquivo truncado, sintaxe invalida) **nao** e erro: devolve
//! `None` e o chamador cai no scanner lexico — o indice nunca perde um arquivo.

use std::collections::BTreeSet;

use rustpython_ast as py;
use rustpython_ast::{Ranged, Visitor};
use rustpython_parser::Mode;

use crate::refs::{FileRef, MAX_REFS_PER_FILE};
use crate::symbols::{Lang, Symbol, SymbolExtractor, SymbolKind};

/// Extrator com AST do Python.
pub struct PyAst;

impl SymbolExtractor for PyAst {
    fn langs(&self) -> &'static [Lang] {
        &[Lang::Python]
    }

    fn extract(&self, path: &str, content: &str) -> Option<Vec<Symbol>> {
        let body = suite(path, content)?;
        let starts = line_starts(content);
        let lines: Vec<&str> = content.lines().collect();
        let mut out: Vec<Symbol> = Vec::new();
        collect_body(&body, &starts, &lines, &mut out, false);
        out.sort_by_key(|s| s.line);
        Some(out)
    }
}

/// Faz o parse do modulo. `None` quando o arquivo nao e Python valido.
fn suite(path: &str, content: &str) -> Option<py::Suite> {
    match rustpython_parser::parse(content, Mode::Module, path).ok()? {
        py::Mod::Module(m) => Some(m.body),
        _ => None,
    }
}

/// Offsets (em bytes) do inicio de cada linha.
fn line_starts(content: &str) -> Vec<u32> {
    let mut v = vec![0u32];
    for (i, b) in content.bytes().enumerate() {
        if b == b'\n' {
            v.push((i + 1) as u32);
        }
    }
    v
}

/// Offset (bytes, 0-based) -> linha (1-based).
fn line_of(starts: &[u32], off: u32) -> u32 {
    starts.partition_point(|s| *s <= off) as u32
}

/// Linha do `def`/`class`: o `range` do no pode comecar no decorador.
fn def_line(starts: &[u32], lines: &[&str], start: u32) -> u32 {
    let mut line = line_of(starts, start);
    while let Some(text) = lines.get(line.saturating_sub(1) as usize) {
        let t = text.trim_start();
        if t.starts_with('@') || t.is_empty() {
            line += 1;
        } else {
            break;
        }
    }
    line
}

/// Docstring: primeiro `Expr(Constant(Str))` do corpo, com as quebras colapsadas.
fn docstring(body: &[py::Stmt]) -> String {
    if let Some(py::Stmt::Expr(e)) = body.first() {
        if let py::Expr::Constant(c) = e.value.as_ref() {
            if let py::Constant::Str(s) = &c.value {
                return s
                    .lines()
                    .map(str::trim)
                    .filter(|l| !l.is_empty())
                    .collect::<Vec<_>>()
                    .join(" ");
            }
        }
    }
    String::new()
}

/// Percorre o corpo. Entra em `class` (os `def` de dentro viram `Method`), mas
/// **nao** em corpo de funcao: o outline guarda o topo e os membros de classe.
fn collect_body(
    body: &[py::Stmt],
    starts: &[u32],
    lines: &[&str],
    out: &mut Vec<Symbol>,
    in_class: bool,
) {
    for stmt in body {
        match stmt {
            py::Stmt::FunctionDef(f) => {
                let kind = if in_class {
                    SymbolKind::Method
                } else {
                    SymbolKind::Function
                };
                push(
                    out,
                    starts,
                    lines,
                    f.name.as_str(),
                    kind,
                    f.range(),
                    &f.body,
                );
            }
            py::Stmt::AsyncFunctionDef(f) => {
                let kind = if in_class {
                    SymbolKind::Method
                } else {
                    SymbolKind::Function
                };
                push(
                    out,
                    starts,
                    lines,
                    f.name.as_str(),
                    kind,
                    f.range(),
                    &f.body,
                );
            }
            py::Stmt::ClassDef(c) => {
                push(
                    out,
                    starts,
                    lines,
                    c.name.as_str(),
                    SymbolKind::Class,
                    c.range(),
                    &c.body,
                );
                collect_body(&c.body, starts, lines, out, true);
            }
            _ => {}
        }
    }
}

fn push(
    out: &mut Vec<Symbol>,
    starts: &[u32],
    lines: &[&str],
    name: &str,
    kind: SymbolKind,
    range: py::text_size::TextRange,
    body: &[py::Stmt],
) {
    let start = range.start().to_u32();
    let end = range.end().to_u32();
    let line = def_line(starts, lines, start);
    let last_off = end.saturating_sub(1).max(start);
    let end_line = line_of(starts, last_off).max(line);
    let signature = lines
        .get(line.saturating_sub(1) as usize)
        .map(|l| l.trim().to_string())
        .unwrap_or_default();
    out.push(Symbol {
        name: name.to_string(),
        kind,
        line,
        end_line,
        signature,
        doc: docstring(body),
    });
}

// ---------------------------------------------------------------------------
// Referencias (ADR-020) pelo AST
// ---------------------------------------------------------------------------

/// Referencias do arquivo Python: chamadas (`baz()`, `obj.qux()`) e acessos a
/// atributo (`obj.valor`). `None` quando o arquivo nao faz parse.
pub fn refs(path: &str, content: &str) -> Option<Vec<FileRef>> {
    let body = suite(path, content)?;
    let starts = line_starts(content);
    let mut v = Refs {
        starts: &starts,
        out: Vec::new(),
        seen: BTreeSet::new(),
    };
    for stmt in body {
        v.visit_stmt(stmt);
    }
    v.out
        .sort_by(|a, b| (a.line, &a.name, b.call).cmp(&(b.line, &b.name, a.call)));
    Some(v.out)
}

struct Refs<'a> {
    starts: &'a [u32],
    out: Vec<FileRef>,
    seen: BTreeSet<(String, u32)>,
}

impl Refs<'_> {
    fn push(&mut self, name: &str, line: u32, call: bool) {
        if name.is_empty() || self.out.len() >= MAX_REFS_PER_FILE {
            return;
        }
        // A chamada (`qux()`) e registrada antes do atributo (`obj.qux`): a
        // primeira insercao na mesma linha vence e marca `call = true`.
        if self.seen.insert((name.to_string(), line)) {
            self.out.push(FileRef {
                name: name.to_string(),
                line,
                call,
            });
        }
    }
}

impl Visitor for Refs<'_> {
    fn visit_expr_call(&mut self, node: py::ExprCall) {
        let line = line_of(self.starts, node.range().start().to_u32());
        match node.func.as_ref() {
            py::Expr::Name(n) => {
                let name = n.id.as_str().to_string();
                self.push(&name, line, true);
            }
            py::Expr::Attribute(a) => {
                let name = a.attr.as_str().to_string();
                self.push(&name, line, true);
            }
            _ => {}
        }
        self.generic_visit_expr_call(node);
    }

    fn visit_expr_attribute(&mut self, node: py::ExprAttribute) {
        let line = line_of(self.starts, node.range().start().to_u32());
        let name = node.attr.as_str().to_string();
        self.push(&name, line, false);
        self.generic_visit_expr_attribute(node);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classe_metodo_async_e_funcao() {
        let src = "class Foo:\n    \"\"\"classe\"\"\"\n\n    def bar(self):\n        return 1\n\n    async def baz(self):\n        pass\n\nasync def topo():\n    pass\n";
        let syms = PyAst.extract("a.py", src).expect("python valido faz parse");
        let nomes: Vec<(&str, SymbolKind)> =
            syms.iter().map(|s| (s.name.as_str(), s.kind)).collect();
        assert_eq!(
            nomes,
            vec![
                ("Foo", SymbolKind::Class),
                ("bar", SymbolKind::Method),
                ("baz", SymbolKind::Method),
                ("topo", SymbolKind::Function),
            ],
            "{syms:?}"
        );
        let foo = &syms[0];
        assert_eq!(
            (foo.line, foo.end_line),
            (1, 8),
            "linha e fim pelo range: {foo:?}"
        );
        assert_eq!(foo.doc, "classe");
        let bar = &syms[1];
        assert_eq!((bar.line, bar.end_line), (4, 5), "{bar:?}");
        assert_eq!(bar.signature, "def bar(self):");
    }

    #[test]
    fn decorador_nao_e_a_linha_do_simbolo() {
        let src = "@deco\n@outro(1)\ndef foo():\n    pass\n";
        let syms = PyAst.extract("a.py", src).unwrap();
        assert_eq!(syms.len(), 1, "{syms:?}");
        assert_eq!(syms[0].line, 3, "a linha e a do `def`");
        assert_eq!(syms[0].signature, "def foo():");
    }

    #[test]
    fn docstring_de_varias_linhas_vira_uma() {
        let src = "def foo():\n    \"\"\"faz algo\n    em duas linhas\"\"\"\n    return 1\n";
        let syms = PyAst.extract("a.py", src).unwrap();
        assert_eq!(syms[0].doc, "faz algo em duas linhas");
    }

    #[test]
    fn funcao_aninhada_em_funcao_nao_entra_no_outline() {
        let src = "def fora():\n    def dentro():\n        pass\n    return dentro\n";
        let syms = PyAst.extract("a.py", src).unwrap();
        let nomes: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(
            nomes,
            vec!["fora"],
            "so o topo e os membros de classe: {syms:?}"
        );
    }

    #[test]
    fn sintaxe_invalida_devolve_none() {
        assert!(PyAst
            .extract("a.py", "def quebrada(:\n    pass\n")
            .is_none());
        assert!(refs("a.py", "class (").is_none());
    }

    #[test]
    fn refs_do_ast_pegam_chamada_e_acesso_e_ignoram_declaracao() {
        let src = "class Foo:\n    def bar(self):\n        return baz()\n\nasync def usa():\n    x = obj.valor\n    y = obj.faz()\n";
        let refs = refs("a.py", src).expect("parseia");
        let nomes: Vec<(&str, bool)> = refs.iter().map(|r| (r.name.as_str(), r.call)).collect();
        assert!(nomes.contains(&("baz", true)), "chamada: {refs:?}");
        assert!(nomes.contains(&("faz", true)), "metodo chamado: {refs:?}");
        assert!(
            nomes.contains(&("valor", false)),
            "acesso a atributo: {refs:?}"
        );
        assert!(
            !refs.iter().any(|r| r.name == "Foo"),
            "class nao e uso: {refs:?}"
        );
        assert!(
            !refs.iter().any(|r| r.name == "bar"),
            "def nao e uso: {refs:?}"
        );
    }

    #[test]
    fn refs_nao_leem_string_nem_comentario() {
        let src = "def a():\n    # baz()\n    s = \"baz()\"\n    return s\n";
        let refs = refs("a.py", src).unwrap();
        assert!(refs.is_empty(), "string e comentario nao sao uso: {refs:?}");
    }

    #[test]
    fn instanciar_classe_conta_como_chamada() {
        let src = "def usa():\n    return Foo()\n";
        let refs = refs("a.py", src).unwrap();
        let foo = refs.iter().find(|r| r.name == "Foo").expect("Foo() e uso");
        assert!(foo.call, "instanciacao e chamada: {refs:?}");
    }

    #[test]
    fn chamada_e_atributo_na_mesma_linha_nao_duplicam() {
        let src = "def usa():\n    return obj.qux()\n";
        let refs = refs("a.py", src).unwrap();
        let qux: Vec<&FileRef> = refs.iter().filter(|r| r.name == "qux").collect();
        assert_eq!(qux.len(), 1, "uma entrada por (nome, linha): {refs:?}");
        assert!(qux[0].call, "a chamada vence: {refs:?}");
    }
}
