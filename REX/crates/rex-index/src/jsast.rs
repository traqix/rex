//! AST real de JS/TS (ADR-032): `tree-sitter` atras do `SymbolExtractor` e da
//! extracao de referencias.
//!
//! Fecha o conjunto de linguagens que o indice declara como fonte: Rust (`syn`,
//! ADR-022), Python (`rustpython-parser`, ADR-024) e agora JS/TS. O scanner
//! lexico (`symbols.rs`) continua sendo a **queda** para o que nao faz parse.
//!
//! O que o AST resolve em relacao ao scanner de linhas:
//!
//! - **metodo vs funcao** sai do AST (`method_definition` dentro de
//!   `class_body`), nao da indentacao;
//! - **`const f = () => {}`** e' funcao de verdade (`arrow_function` no valor do
//!   declarador), nao "const" com heuristica de `=>`;
//! - **classe anonima** (`export default class {}`) e `function` sem nome nao
//!   viram simbolo com nome vazio;
//! - **comentario e string viram nos proprios**: `// function falsa() {}` e
//!   `` `${falsa()}` `` nao produzem simbolo nem referencia falsa; template
//!   literal com `${real()}` **produz** a chamada de verdade;
//! - **linha e fim exatos** pelo `start_position`/`end_position` do no.
//!
//! Sintaxe invalida (`root.has_error()`) devolve `None` — o chamador cai no
//! scanner lexico e o indice **nunca perde arquivo**.

use std::collections::BTreeSet;

use tree_sitter::{Language, Node, Parser};

use crate::refs::{FileRef, MAX_REFS_PER_FILE};
use crate::symbols::{Lang, Symbol, SymbolExtractor, SymbolKind};

/// Teto de profundidade da caminhada (o parser aguenta mais; isto e' sanidade
/// contra arvore patologica em arquivo gerado).
const MAX_DEPTH: usize = 64;
/// Tamanho maximo da assinatura guardada no simbolo.
const MAX_SIG: usize = 160;

/// Extrator com AST de JS/TS.
pub struct JsAst;

impl SymbolExtractor for JsAst {
    fn langs(&self) -> &'static [Lang] {
        &[Lang::JsTs]
    }

    fn extract(&self, path: &str, content: &str) -> Option<Vec<Symbol>> {
        let tree = parse(path, content)?;
        let src = content.as_bytes();
        let mut out: Vec<Symbol> = Vec::new();
        let mut c = Collector { src, out: &mut out };
        c.walk(tree.root_node(), 0, false);
        out.sort_by_key(|s| s.line);
        Some(out)
    }
}

/// Escolhe a gramatica pela extensao e faz o parse. `None` = nao faz parse
/// (sintaxe invalida) ou extensao sem gramatica.
fn parse(path: &str, content: &str) -> Option<tree_sitter::Tree> {
    let lang = language_for(path)?;
    let mut parser = Parser::new();
    parser.set_language(&lang).ok()?;
    let tree = parser.parse(content, None)?;
    // `has_error` cobre ERROR e MISSING: e' o sinal de "nao deu para confiar".
    if tree.root_node().has_error() {
        return None;
    }
    Some(tree)
}

fn language_for(path: &str) -> Option<Language> {
    let ext = path.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
    match ext.as_str() {
        "ts" => Some(tree_sitter_typescript::LANGUAGE_TYPESCRIPT.into()),
        "tsx" => Some(tree_sitter_typescript::LANGUAGE_TSX.into()),
        "js" | "jsx" | "mjs" | "cjs" => Some(tree_sitter_javascript::LANGUAGE.into()),
        _ => None,
    }
}

fn text<'a>(node: Node, src: &'a [u8]) -> &'a str {
    node.utf8_text(src).unwrap_or("")
}

/// Linha 1-based do inicio do no.
fn line_of(node: Node) -> u32 {
    node.start_position().row as u32 + 1
}

/// Linha 1-based do fim do no. O `end_position` e' exclusivo: quando cai na
/// coluna 0 da linha seguinte, o no terminou na linha anterior.
fn end_line_of(node: Node) -> u32 {
    let start = node.start_position().row as u32 + 1;
    let end = node.end_position().row as u32 + 1;
    if node.end_position().column == 0 && end > start {
        end - 1
    } else {
        end
    }
}

/// Primeira linha do no, aparada e limitada.
fn signature_of(node: Node, src: &[u8]) -> String {
    let raw = text(node, src);
    let first = raw.lines().next().unwrap_or("");
    first.trim().chars().take(MAX_SIG).collect()
}

// ---------------------------------------------------------------------------
// Simbolos
// ---------------------------------------------------------------------------

struct Collector<'a> {
    src: &'a [u8],
    out: &'a mut Vec<Symbol>,
}

impl Collector<'_> {
    fn walk(&mut self, node: Node, depth: usize, in_class: bool) {
        if depth > MAX_DEPTH {
            return;
        }
        match node.kind() {
            // --- classes ---
            "class_declaration" | "abstract_class_declaration" => {
                if self.push(node, SymbolKind::Class, "name", in_class) {
                    if let Some(body) = node.child_by_field_name("body") {
                        self.children(body, depth + 1, true);
                    }
                }
                return;
            }
            // --- funcoes e metodos ---
            "function_declaration" | "generator_function_declaration" | "function_signature" => {
                let kind = if in_class {
                    SymbolKind::Method
                } else {
                    SymbolKind::Function
                };
                self.push(node, kind, "name", in_class);
                // Nao desce no corpo: funcao aninhada nao polui o outline.
                return;
            }
            "method_definition" => {
                self.push(node, SymbolKind::Method, "name", in_class);
                return;
            }
            // --- tipos do TypeScript ---
            "interface_declaration" => {
                self.push(node, SymbolKind::Trait, "name", in_class);
                return;
            }
            "enum_declaration" => {
                self.push(node, SymbolKind::Enum, "name", in_class);
                return;
            }
            "type_alias_declaration" => {
                self.push(node, SymbolKind::Const, "name", in_class);
                return;
            }
            // --- `const f = () => {}` / `const A = class {}` / `const X = 1` ---
            "variable_declarator" => {
                let value_kind = node.child_by_field_name("value").map(|v| v.kind());
                let kind = match value_kind {
                    Some("arrow_function")
                    | Some("function_expression")
                    | Some("generator_function")
                    | Some("function") => SymbolKind::Function,
                    Some("class") => SymbolKind::Class,
                    _ => SymbolKind::Const,
                };
                self.push(node, kind, "name", in_class);
                return;
            }
            _ => {}
        }
        self.children(node, depth + 1, in_class);
    }

    fn children(&mut self, node: Node, depth: usize, in_class: bool) {
        let mut cursor = node.walk();
        for child in node.children(&mut cursor) {
            if child.is_named() {
                self.walk(child, depth, in_class);
            }
        }
    }

    /// Registra o no como simbolo. `false` quando nao ha nome (classe anonima,
    /// funcao sem nome) — nesse caso o chamador nao desce.
    fn push(&mut self, node: Node, kind: SymbolKind, name_field: &str, _in_class: bool) -> bool {
        let Some(name_node) = node.child_by_field_name(name_field) else {
            return false;
        };
        let name = match name_node.kind() {
            "identifier"
            | "type_identifier"
            | "property_identifier"
            | "private_property_identifier" => text(name_node, self.src).to_string(),
            // `[computado]()` e `"string"()` nao tem nome estavel: fora do outline.
            _ => return false,
        };
        if name.is_empty() {
            return false;
        }
        let mut line = line_of(node);
        let sig = signature_of(node, self.src);
        // Decorador antes da classe: a linha do simbolo e' a do `class`.
        let mut probe = line;
        while probe > 0 && probe <= self.src.len() as u32 {
            let l = self.line_text(probe);
            if l.trim_start().starts_with('@') {
                line = probe + 1;
                probe += 1;
                continue;
            }
            break;
        }
        let end_line = end_line_of(node).max(line);
        self.out.push(Symbol {
            name,
            kind,
            line,
            end_line,
            signature: if line == line_of(node) {
                sig
            } else {
                self.line_text(line).trim().chars().take(MAX_SIG).collect()
            },
            doc: self.doc_of(node),
        });
        true
    }

    fn line_text(&self, line: u32) -> &str {
        let s = std::str::from_utf8(self.src).unwrap_or("");
        s.lines().nth(line.saturating_sub(1) as usize).unwrap_or("")
    }

    /// Comentario imediatamente acima (`//` ou `/** */`). Sobe um nivel quando o
    /// no esta dentro de `export_statement`, porque o comentario fica antes do
    /// `export`.
    fn doc_of(&self, node: Node) -> String {
        let mut anchor = node;
        if let Some(p) = node.parent() {
            if p.kind() == "export_statement" {
                anchor = p;
            }
        }
        let mut parts: Vec<String> = Vec::new();
        let mut sib = anchor.prev_named_sibling();
        while let Some(s) = sib {
            if s.kind() != "comment" {
                break;
            }
            let raw = text(s, self.src);
            if let Some(rest) = raw.strip_prefix("//") {
                // `@param`/`@returns` e' ficha de contrato, nao descricao:
                // a partir da primeira tag o `doc` para.
                if rest.trim().starts_with('@') {
                    break;
                }
                parts.push(rest.trim().to_string());
            } else if let Some(rest) = raw.strip_prefix("/*") {
                let body = rest.trim_end_matches('/').trim_end_matches('*');
                for l in body.lines() {
                    let l = l.trim().trim_start_matches('*').trim();
                    // JSDoc: a descricao acaba na primeira tag (`@param a`).
                    if l.starts_with('@') {
                        break;
                    }
                    if !l.is_empty() {
                        parts.push(l.to_string());
                    }
                }
            }
            sib = s.prev_named_sibling();
        }
        parts.reverse();
        parts.join(" ").trim().to_string()
    }
}

// ---------------------------------------------------------------------------
// Referencias (ADR-020) pelo AST
// ---------------------------------------------------------------------------

/// Referencias do arquivo JS/TS: chamadas (`baz()`, `obj.qux()`, `new Foo()`) e
/// acessos qualificados (`obj.valor`). `None` quando o arquivo nao faz parse.
pub fn refs(path: &str, content: &str) -> Option<Vec<FileRef>> {
    let tree = parse(path, content)?;
    let src = content.as_bytes();
    let mut r = Refs {
        src,
        out: Vec::new(),
        seen: BTreeSet::new(),
    };
    r.walk(tree.root_node(), 0);
    r.out
        .sort_by(|a, b| (a.line, &a.name, b.call).cmp(&(b.line, &b.name, a.call)));
    Some(r.out)
}

struct Refs<'a> {
    src: &'a [u8],
    out: Vec<FileRef>,
    seen: BTreeSet<(String, u32)>,
}

impl Refs<'_> {
    fn push(&mut self, name: &str, line: u32, call: bool) {
        if name.is_empty() || self.out.len() >= MAX_REFS_PER_FILE {
            return;
        }
        // A chamada vence o acesso na mesma linha: quem chega primeiro marca.
        if self.seen.insert((name.to_string(), line)) {
            self.out.push(FileRef {
                name: name.to_string(),
                line,
                call,
            });
        }
    }

    /// Nome de um callee: `foo` ou `obj.foo` (o segmento final).
    fn callee(&mut self, node: Node, line: u32, call: bool) {
        match node.kind() {
            "identifier" => {
                let n = text(node, self.src).to_string();
                self.push(&n, line, call);
            }
            "member_expression" => {
                if let Some(p) = node.child_by_field_name("property") {
                    if p.kind() == "property_identifier" {
                        let n = text(p, self.src).to_string();
                        self.push(&n, line_of(p), call);
                    }
                }
            }
            _ => {}
        }
    }

    fn walk(&mut self, node: Node, depth: usize) {
        if depth > MAX_DEPTH {
            return;
        }
        match node.kind() {
            "call_expression" => {
                if let Some(f) = node.child_by_field_name("function") {
                    self.callee(f, line_of(f), true);
                }
            }
            "new_expression" => {
                if let Some(c) = node.child_by_field_name("constructor") {
                    self.callee(c, line_of(c), true);
                }
            }
            "member_expression" => {
                if let Some(p) = node.child_by_field_name("property") {
                    if p.kind() == "property_identifier" {
                        let n = text(p, self.src).to_string();
                        self.push(&n, line_of(p), false);
                    }
                }
            }
            _ => {}
        }
        let mut cursor = node.walk();
        for child in node.children(&mut cursor) {
            if child.is_named() {
                self.walk(child, depth + 1);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn nomes(syms: &[Symbol]) -> Vec<(&str, SymbolKind)> {
        syms.iter().map(|s| (s.name.as_str(), s.kind)).collect()
    }

    #[test]
    fn funcao_classe_e_metodo_com_linha_do_ast() {
        let src =
            "class Foo {\n  bar() {\n    return 1;\n  }\n}\n\nfunction topo() {\n  return 2;\n}\n";
        let syms = JsAst.extract("a.js", src).expect("js valido faz parse");
        assert_eq!(
            nomes(&syms),
            vec![
                ("Foo", SymbolKind::Class),
                ("bar", SymbolKind::Method),
                ("topo", SymbolKind::Function),
            ],
            "{syms:?}"
        );
        assert_eq!((syms[0].line, syms[0].end_line), (1, 5));
        assert_eq!((syms[1].line, syms[1].end_line), (2, 4), "{:?}", syms[1]);
        assert_eq!(syms[1].signature, "bar() {");
    }

    #[test]
    fn arrow_function_e_funcao_e_nao_const() {
        let src = "const soma = (a, b) => a + b;\nconst LIMITE = 10;\n";
        let syms = JsAst.extract("a.js", src).unwrap();
        assert_eq!(
            nomes(&syms),
            vec![
                ("soma", SymbolKind::Function),
                ("LIMITE", SymbolKind::Const)
            ],
            "{syms:?}"
        );
        assert_eq!(syms[0].line, 1);
    }

    #[test]
    fn funcao_aninhada_e_classe_anonima_nao_entram() {
        let src = "export default class {\n  oi() {}\n}\n\nfunction fora() {\n  function dentro() {}\n  return dentro;\n}\n";
        let syms = JsAst.extract("a.js", src).unwrap();
        let ns: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert!(
            !ns.contains(&"dentro"),
            "funcao aninhada fora do outline: {syms:?}"
        );
        assert!(ns.contains(&"fora"));
        assert_eq!(
            syms.iter().filter(|s| s.name == "oi").count(),
            1,
            "metodo da classe anonima: {syms:?}"
        );
    }

    #[test]
    fn comentario_e_string_nao_geram_simbolo() {
        let src = "// function falsa() {}\n/* class Fantasma {} */\nconst s = \"function tambem() {}\";\nfunction real() {}\n";
        let syms = JsAst.extract("a.js", src).unwrap();
        let ns: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(
            ns,
            vec!["s", "real"],
            "so o que existe de verdade: {syms:?}"
        );
        assert_eq!(syms[1].line, 4);
    }

    #[test]
    fn typescript_interface_enum_e_tipo() {
        let src = "export interface Opcoes {\n  nome: string;\n}\n\nenum Cor { Vermelho }\n\ntype Id = string;\n\nexport async function carrega(): Promise<void> {}\n";
        let syms = JsAst.extract("a.ts", src).unwrap();
        assert_eq!(
            nomes(&syms),
            vec![
                ("Opcoes", SymbolKind::Trait),
                ("Cor", SymbolKind::Enum),
                ("Id", SymbolKind::Const),
                ("carrega", SymbolKind::Function),
            ],
            "{syms:?}"
        );
        assert_eq!(syms[3].line, 9, "linha do `export async function`");
    }

    #[test]
    fn tsx_aceita_jsx_e_js_nao_aceita_ts() {
        let tsx = "export function Botao() {\n  return <button>ok</button>;\n}\n";
        assert!(
            JsAst.extract("a.tsx", tsx).is_some(),
            "tsx com jsx faz parse"
        );
        let syms = JsAst.extract("a.tsx", tsx).unwrap();
        assert_eq!(nomes(&syms), vec![("Botao", SymbolKind::Function)]);
        // `interface` nao e JavaScript: o parser JS acusa erro -> lexico.
        let ts = "interface X { a: number }\n";
        assert!(
            JsAst.extract("a.js", ts).is_none(),
            "sintaxe TS em .js cai no lexico"
        );
    }

    #[test]
    fn doc_comentario_do_export_vem_junto() {
        let src = "/**\n * Soma dois numeros.\n * @param a\n */\nexport function soma(a, b) {\n  return a + b;\n}\n";
        let syms = JsAst.extract("a.js", src).unwrap();
        assert_eq!(
            syms[0].doc, "Soma dois numeros.",
            "a tag @param e' contrato: {syms:?}"
        );
        assert_eq!(syms[0].line, 5, "a linha e' a do `export function`");
    }

    #[test]
    fn sintaxe_invalida_devolve_none() {
        assert!(JsAst.extract("a.js", "function quebrada( {\n").is_none());
        assert!(refs("a.js", "class {").is_none());
        assert!(JsAst.extract("a.ts", "function f(: {}\n").is_none());
    }

    #[test]
    fn refs_do_ast_pegam_chamada_qualificada_e_new() {
        let src = "function usa() {\n  const x = monta(1);\n  const y = obj.calcula();\n  const z = new Foo();\n  return obj.valor;\n}\n";
        let refs = refs("a.js", src).expect("parseia");
        let ns: Vec<(&str, bool)> = refs.iter().map(|r| (r.name.as_str(), r.call)).collect();
        assert!(ns.contains(&("monta", true)), "chamada direta: {refs:?}");
        assert!(ns.contains(&("calcula", true)), "metodo chamado: {refs:?}");
        assert!(
            ns.contains(&("Foo", true)),
            "new conta como chamada: {refs:?}"
        );
        assert!(
            ns.contains(&("valor", false)),
            "acesso qualificado: {refs:?}"
        );
        assert!(
            !refs.iter().any(|r| r.name == "usa"),
            "declaracao nao e uso: {refs:?}"
        );
    }

    #[test]
    fn refs_nao_leem_comentario_nem_string_mas_leem_template() {
        let src = "// falsa()\nconst s = \"tambem()\";\nconst t = `${real()} itens`;\n";
        let refs = refs("a.js", src).unwrap();
        let ns: Vec<&str> = refs.iter().map(|r| r.name.as_str()).collect();
        assert!(!ns.contains(&"falsa"), "comentario: {refs:?}");
        assert!(!ns.contains(&"tambem"), "string: {refs:?}");
        assert!(ns.contains(&"real"), "template literal executa: {refs:?}");
    }

    #[test]
    fn chamada_e_acesso_na_mesma_linha_nao_duplicam() {
        let src = "const y = obj.qux();\n";
        let refs = refs("a.js", src).unwrap();
        let qux: Vec<&FileRef> = refs.iter().filter(|r| r.name == "qux").collect();
        assert_eq!(qux.len(), 1, "uma entrada por (nome, linha): {refs:?}");
        assert!(qux[0].call, "a chamada vence o acesso: {refs:?}");
    }
}
