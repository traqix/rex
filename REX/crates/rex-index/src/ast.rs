//! AST real do Rust (ADR-022): `syn` atras do `SymbolExtractor`.
//!
//! O scanner lexico (`symbols.rs`) continua sendo o padrao de todas as linguagens;
//! para Rust ha agora um parser de verdade. Ganhos concretos:
//!
//! - **o cabecalho de `impl` deixa de poluir o outline** — o lexico enxergava
//!   `impl Foo` como simbolo `Module` e cada `fn` como `Method` por indentacao;
//! - **codigo dentro de comentario de bloco ou de string raw nao vira simbolo**;
//! - **linha e fim exatos** vindos do `span` do parser, nao da contagem de chaves.
//!
//! Nao fazer parse (arquivo truncado, sintaxe invalida) **nao** e erro: devolve
//! `None` e o chamador cai no scanner lexico — o indice nunca perde um arquivo.

use std::collections::BTreeSet;

use proc_macro2::Span;
use syn::spanned::Spanned;
use syn::{Attribute, Expr, ExprLit, Item, Lit, Meta, TraitItem};

use crate::refs::{FileRef, MAX_REFS_PER_FILE};
use crate::symbols::{Lang, Symbol, SymbolExtractor, SymbolKind};

/// Extrator com AST do Rust (`syn`, features `full` + `visit`).
pub struct RustAst;

impl SymbolExtractor for RustAst {
    fn langs(&self) -> &'static [Lang] {
        &[Lang::Rust]
    }

    fn extract(&self, _path: &str, content: &str) -> Option<Vec<Symbol>> {
        let file = syn::parse_file(content).ok()?;
        let lines: Vec<&str> = content.lines().collect();
        let mut out: Vec<Symbol> = Vec::new();
        collect(&file.items, &lines, &mut out, false);
        out.sort_by_key(|s| s.line);
        Some(out)
    }
}

/// Percorre os itens na ordem do arquivo. `in_impl` marca o que e metodo.
fn collect(items: &[Item], lines: &[&str], out: &mut Vec<Symbol>, in_impl: bool) {
    for item in items {
        match item {
            Item::Fn(f) => {
                let kind = if in_impl {
                    SymbolKind::Method
                } else {
                    SymbolKind::Function
                };
                push(
                    out,
                    lines,
                    &f.sig.ident.to_string(),
                    kind,
                    f.sig.fn_token.span,
                    f.span(),
                    &f.attrs,
                );
            }
            Item::Struct(s) => push(
                out,
                lines,
                &s.ident.to_string(),
                SymbolKind::Struct,
                s.struct_token.span,
                s.span(),
                &s.attrs,
            ),
            Item::Enum(e) => push(
                out,
                lines,
                &e.ident.to_string(),
                SymbolKind::Enum,
                e.enum_token.span,
                e.span(),
                &e.attrs,
            ),
            Item::Trait(t) => {
                push(
                    out,
                    lines,
                    &t.ident.to_string(),
                    SymbolKind::Trait,
                    t.trait_token.span,
                    t.span(),
                    &t.attrs,
                );
                for ti in &t.items {
                    if let TraitItem::Fn(f) = ti {
                        push(
                            out,
                            lines,
                            &f.sig.ident.to_string(),
                            SymbolKind::Method,
                            f.sig.fn_token.span,
                            f.span(),
                            &f.attrs,
                        );
                    }
                }
            }
            Item::Const(c) => push(
                out,
                lines,
                &c.ident.to_string(),
                SymbolKind::Const,
                c.const_token.span,
                c.span(),
                &c.attrs,
            ),
            Item::Static(s) => push(
                out,
                lines,
                &s.ident.to_string(),
                SymbolKind::Const,
                s.static_token.span,
                s.span(),
                &s.attrs,
            ),
            Item::Mod(m) => {
                push(
                    out,
                    lines,
                    &m.ident.to_string(),
                    SymbolKind::Module,
                    m.mod_token.span,
                    m.span(),
                    &m.attrs,
                );
                if let Some((_, inner)) = &m.content {
                    collect(inner, lines, out, false);
                }
            }
            Item::Impl(i) => collect_impl(i, lines, out),
            _ => {}
        }
    }
}

/// Itens de um `impl` (metodos, constantes e tipos associados) sao `ImplItem`, nao `Item`.
fn collect_impl(i: &syn::ItemImpl, lines: &[&str], out: &mut Vec<Symbol>) {
    for ii in &i.items {
        match ii {
            syn::ImplItem::Fn(f) => push(
                out,
                lines,
                &f.sig.ident.to_string(),
                SymbolKind::Method,
                f.sig.fn_token.span,
                f.span(),
                &f.attrs,
            ),
            syn::ImplItem::Const(c) => push(
                out,
                lines,
                &c.ident.to_string(),
                SymbolKind::Const,
                c.const_token.span,
                c.span(),
                &c.attrs,
            ),
            _ => {}
        }
    }
}

fn push(
    out: &mut Vec<Symbol>,
    lines: &[&str],
    name: &str,
    kind: SymbolKind,
    at: Span,
    whole: Span,
    attrs: &[Attribute],
) {
    let line = at.start().line as u32;
    let end_line = whole.end().line as u32;
    let signature = lines
        .get(line.saturating_sub(1) as usize)
        .map(|l| l.trim().trim_end().to_string())
        .unwrap_or_default();
    out.push(Symbol {
        name: name.to_string(),
        kind,
        line,
        end_line: end_line.max(line),
        signature,
        doc: doc_of(attrs),
    });
}

// ---------------------------------------------------------------------------
// Referencias (ADR-020) pelo AST
// ---------------------------------------------------------------------------

/// Referencias do arquivo Rust, vindas do `syn` e nao do lexer.
///
/// O ganho sobre o scanner lexico e a **precisao**: `syn::visit` so entrega
/// `ExprCall`/`ExprMethodCall`/`ExprPath` de verdade — comentario, string, macro
/// e nome de campo nao passam por aqui. Homônimo em posicao de valor (`let foo = 1`)
/// deixa de virar "uso de foo".
///
/// `None` quando o arquivo nao faz parse: o chamador cai no scanner lexico.
pub fn refs(path: &str, content: &str) -> Option<Vec<FileRef>> {
    let _ = path;
    let file = syn::parse_file(content).ok()?;
    use syn::visit::Visit as _;
    let mut v = RustRefs {
        out: Vec::new(),
        seen: BTreeSet::new(),
        locals: BTreeSet::new(),
    };
    v.visit_file(&file);
    v.out
        .sort_by(|a, b| (a.line, &a.name, b.call).cmp(&(b.line, &b.name, a.call)));
    Some(v.out)
}

struct RustRefs {
    out: Vec<FileRef>,
    seen: BTreeSet<(String, u32)>,
    /// Nomes ligados localmente (`let x`, parametros): nao sao referencia a simbolo do projeto.
    locals: BTreeSet<String>,
}

impl RustRefs {
    fn push(&mut self, name: &str, line: u32, call: bool) {
        if name.is_empty() || self.out.len() >= MAX_REFS_PER_FILE {
            return;
        }
        if self.seen.insert((name.to_string(), line)) {
            self.out.push(FileRef {
                name: name.to_string(),
                line,
                call,
            });
        }
    }

    fn line_of(span: Span) -> u32 {
        span.start().line as u32
    }
}

impl<'a> syn::visit::Visit<'a> for RustRefs {
    /// `foo(...)`: chamada direta. Guarda o nome chamado.
    fn visit_expr_call(&mut self, node: &'a syn::ExprCall) {
        if let syn::Expr::Path(p) = &*node.func {
            if let Some(id) = p.path.get_ident() {
                self.push(&id.to_string(), Self::line_of(id.span()), true);
            } else {
                // `Foo::new()`: o tipo `Foo` e referencia tanto quanto o `new`.
                let n = p.path.segments.len();
                for (i, seg) in p.path.segments.iter().enumerate() {
                    let name = seg.ident.to_string();
                    let is_local = self.locals.contains(&name);
                    if is_local {
                        continue;
                    }
                    self.push(&name, Self::line_of(seg.ident.span()), i + 1 == n);
                }
            }
        }
        syn::visit::visit_expr_call(self, node);
    }

    /// Consumo de caminho (`Foo`, `a::b::Bar`): conta o ultimo segmento.
    fn visit_expr_path(&mut self, node: &'a syn::ExprPath) {
        if let Some(last) = node.path.segments.last() {
            let name = last.ident.to_string();
            // Nome local (`let x = 1; x`) nao e uso de simbolo do projeto.
            if !self.locals.contains(&name) {
                self.push(&name, Self::line_of(last.ident.span()), false);
            }
        }
        syn::visit::visit_expr_path(self, node);
    }

    /// `obj.foo` / `obj.foo()`: o metodo/atributo usado e o ultimo segmento.
    fn visit_expr_method_call(&mut self, node: &'a syn::ExprMethodCall) {
        self.push(
            &node.method.to_string(),
            Self::line_of(node.method.span()),
            true,
        );
        syn::visit::visit_expr_method_call(self, node);
    }

    /// `obj.campo`: acesso a campo (nao e chamada).
    fn visit_expr_field(&mut self, node: &'a syn::ExprField) {
        if let syn::Member::Named(id) = &node.member {
            self.push(&id.to_string(), Self::line_of(id.span()), false);
        }
        syn::visit::visit_expr_field(self, node);
    }

    /// `let x = ...` / `let (a, b) = ...`: registra os nomes locais.
    fn visit_local(&mut self, node: &'a syn::Local) {
        let mut names: Vec<String> = Vec::new();
        collect_pat_names(&node.pat, &mut names);
        for n in &names {
            self.locals.insert(n.clone());
        }
        syn::visit::visit_local(self, node);
    }

    /// `fn f(a: T, b: U)`: parametros sao locais, nao referencias.
    fn visit_fn_arg(&mut self, node: &'a syn::FnArg) {
        let mut names: Vec<String> = Vec::new();
        match node {
            syn::FnArg::Typed(p) => collect_pat_names(&p.pat, &mut names),
            syn::FnArg::Receiver(_) => names.push("self".to_string()),
        }
        for n in &names {
            self.locals.insert(n.clone());
        }
        syn::visit::visit_fn_arg(self, node);
    }
}

/// Nomes declarados por um padrao (`x`, `(a, b)`, `Foo { campo }`).
fn collect_pat_names(pat: &syn::Pat, out: &mut Vec<String>) {
    match pat {
        syn::Pat::Ident(p) => out.push(p.ident.to_string()),
        syn::Pat::Tuple(p) => p.elems.iter().for_each(|e| collect_pat_names(e, out)),
        syn::Pat::TupleStruct(p) => p.elems.iter().for_each(|e| collect_pat_names(e, out)),
        syn::Pat::Struct(p) => p.fields.iter().for_each(|f| collect_pat_names(&f.pat, out)),
        syn::Pat::Slice(p) => p.elems.iter().for_each(|e| collect_pat_names(e, out)),
        syn::Pat::Reference(p) => collect_pat_names(&p.pat, out),
        syn::Pat::Type(p) => collect_pat_names(&p.pat, out),
        _ => {}
    }
}

/// Documentacao dos atributos `#[doc = "..."]` (o que `///` vira no AST).
fn doc_of(attrs: &[Attribute]) -> String {
    let mut parts: Vec<String> = Vec::new();
    for a in attrs {
        if !a.path().is_ident("doc") {
            continue;
        }
        if let Meta::NameValue(nv) = &a.meta {
            if let Expr::Lit(ExprLit {
                lit: Lit::Str(s), ..
            }) = &nv.value
            {
                parts.push(s.value().trim().to_string());
            }
        }
    }
    parts.join(" ").trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::symbols::extract_symbols_ex;

    #[test]
    fn pega_itens_com_linha_e_fim_exatos() {
        let src = "pub struct Foo {\n    x: i32,\n}\n\npub enum E { A }\n\npub trait T {\n    fn m(&self);\n}\n\npub const K: i32 = 1;\n";
        let syms = RustAst.extract("a.rs", src).expect("parseia");
        let nomes: Vec<(&str, SymbolKind)> =
            syms.iter().map(|s| (s.name.as_str(), s.kind)).collect();
        assert_eq!(
            nomes,
            vec![
                ("Foo", SymbolKind::Struct),
                ("E", SymbolKind::Enum),
                ("T", SymbolKind::Trait),
                ("m", SymbolKind::Method),
                ("K", SymbolKind::Const),
            ],
            "{syms:?}"
        );
        let foo = &syms[0];
        assert_eq!(
            (foo.line, foo.end_line),
            (1, 3),
            "linha e fim do span: {foo:?}"
        );
        assert_eq!(foo.signature, "pub struct Foo {");
        assert_eq!((syms[2].line, syms[2].end_line), (7, 9), "trait: {syms:?}");
        assert_eq!(
            (syms[3].line, syms[3].end_line),
            (8, 8),
            "metodo de trait: {syms:?}"
        );
    }

    #[test]
    fn cabecalho_de_impl_nao_e_simbolo() {
        let src = "pub struct S;\n\nimpl S {\n    pub fn novo() -> Self { S }\n}\n";
        let syms = RustAst.extract("a.rs", src).unwrap();
        let nomes: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(
            nomes,
            vec!["S", "novo"],
            "o `impl` nao vira linha no outline: {syms:?}"
        );
        assert_eq!(syms[1].kind, SymbolKind::Method);
        assert_eq!((syms[1].line, syms[1].end_line), (4, 4));
    }

    #[test]
    fn comentario_de_bloco_e_string_nao_viram_simbolo() {
        let src = "/*\nfn falsa() {}\n*/\npub fn real() { let s = \"fn outra() {}\"; }\n";
        let syms = RustAst.extract("a.rs", src).unwrap();
        let nomes: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(nomes, vec!["real"], "{syms:?}");
    }

    #[test]
    fn doc_vem_do_atributo_e_a_linha_e_a_do_fn() {
        let src = "/// explica\n/// em duas linhas\npub fn foo() {}\n";
        let syms = RustAst.extract("a.rs", src).unwrap();
        assert_eq!(syms[0].doc, "explica em duas linhas");
        assert_eq!(syms[0].line, 3, "a linha e a do `fn`, nao a do doc");
    }

    #[test]
    fn mod_inline_entra_no_indice() {
        let src = "pub mod m {\n    pub fn dentro() {}\n}\n";
        let syms = RustAst.extract("a.rs", src).unwrap();
        let nomes: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(nomes, vec!["m", "dentro"], "{syms:?}");
    }

    #[test]
    fn arquivo_que_nao_compila_cai_no_lexico() {
        let src = "pub fn quebrada( { \n";
        assert!(
            RustAst.extract("a.rs", src).is_none(),
            "sem parse nao ha AST"
        );
        let (syms, ast) = extract_symbols_ex("a.rs", src);
        assert!(!ast, "marca como lexico");
        assert_eq!(syms.len(), 1, "o lexico ainda acha a funcao: {syms:?}");
        assert_eq!(syms[0].name, "quebrada");
    }

    #[test]
    fn refs_por_ast_ignoram_homonimo_em_variavel() {
        // O lexico veria `foo` no `let` e dentro da string; o AST nao.
        let src = "pub fn usa() {\n    let foo = 1;\n    let s = \"foo()\";\n    real();\n}\n";
        let refs = refs("a.rs", src).expect("parseia");
        let nomes: Vec<&str> = refs.iter().map(|r| r.name.as_str()).collect();
        assert!(nomes.contains(&"real"), "chamada real: {refs:?}");
        assert!(
            !nomes.contains(&"foo"),
            "variavel local e string nao sao uso: {refs:?}"
        );
    }

    #[test]
    fn refs_por_ast_pegam_metodo_e_qualificado() {
        let src = "pub fn go(p: &P) {\n    p.salvar();\n    Foo::new();\n}\n";
        let refs = refs("a.rs", src).expect("parseia");
        let achar = |n: &str| refs.iter().find(|r| r.name == n);
        assert!(achar("salvar").is_some_and(|r| r.call), "metodo: {refs:?}");
        assert!(
            achar("Foo").is_some(),
            "o tipo do caminho qualificado conta: {refs:?}"
        );
        assert!(achar("new").is_some_and(|r| r.call), "{refs:?}");
    }

    #[test]
    fn refs_por_ast_marcam_chamada_e_acesso() {
        let src = "pub fn go(s: &S) {\n    direto();\n    s.campo;\n}\n";
        let refs = refs("a.rs", src).expect("parseia");
        assert!(
            refs.iter().any(|r| r.name == "direto" && r.call),
            "{refs:?}"
        );
        assert!(
            refs.iter().any(|r| r.name == "campo" && !r.call),
            "campo e acesso: {refs:?}"
        );
    }

    #[test]
    fn refs_por_ast_devolve_none_quando_nao_compila() {
        assert!(
            refs("a.rs", "pub fn quebrada( {\n").is_none(),
            "sem parse, sem refs de AST"
        );
    }

    #[test]
    fn extract_symbols_ex_marca_quem_teve_ast() {
        let (syms, ast) = extract_symbols_ex("a.rs", "pub fn ok() {}\n");
        assert!(ast, "rust valido = AST");
        assert_eq!(syms[0].name, "ok");
        let (_, ast_py) = extract_symbols_ex("a.py", "def ok():\n    pass\n");
        assert!(ast_py, "python tambem tem AST (ADR-024)");
        let (_, ast_js) = extract_symbols_ex("a.js", "function ok() {}\n");
        assert!(ast_js, "js tambem tem AST (ADR-032)");
        let (_, ast_go) = extract_symbols_ex("a.go", "package main\n\nfunc ok() {}\n");
        assert!(ast_go, "go tem AST (ADR-033)");
        let (_, ast_java) = extract_symbols_ex("A.java", "class A { void m() {} }\n");
        assert!(ast_java, "java tem AST (ADR-033)");
        // `.kt` cai em `Lang::Java` mas nao tem gramatica: segue lexico.
        let (_, ast_kt) = extract_symbols_ex("Main.kt", "fun main() {}\n");
        assert!(!ast_kt, "kotlin nao tem gramatica: lexico");
    }
}
