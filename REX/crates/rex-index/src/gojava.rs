//! AST real de Go e Java (ADR-033): `tree-sitter` atras do `SymbolExtractor` e da
//! extracao de referencias.
//!
//! Fecha a cobertura de linguagens que o indice declara como fonte: Rust (`syn`,
//! ADR-022), Python (`rustpython-parser`, ADR-024), JS/TS (ADR-032) e agora Go e
//! Java. O scanner lexico (`symbols.rs`) continua sendo a **queda** para o que nao
//! faz parse — `.kt` declara `Lang::Java` mas nao tem gramatica aqui, entao cai no
//! lexico de proposito.
//!
//! O que o AST resolve em relacao ao scanner de linhas:
//!
//! - **Go**: `func (r *T) Metodo()` e' metodo pelo no `method_declaration`, nao pela
//!   heuristica de parenteses; `type X struct`/`interface` saem do `type_spec`;
//! - **Java**: metodo vs classe sai do no, entao `@Override` e `public static final`
//!   antes da declaracao nao deslocam nada; `record` e `annotation_type` existem;
//! - **comentario e string viram nos proprios**: nao produzem simbolo nem chamada;
//! - **linha e fim exatos** pelo `start_position`/`end_position` do no.
//!
//! A linha do simbolo e' a do **nome** (nao a do inicio do no): em Java a
//! declaracao comeca nas anotacoes (`@Override`), e a anotacao nao e' o simbolo.
//! A assinatura guardada e' essa mesma linha, aparada.
//!
//! Sintaxe invalida (`root.has_error()`) devolve `None` — o chamador cai no scanner
//! lexico e o indice **nunca perde arquivo**.

use std::collections::BTreeSet;

use tree_sitter::{Language, Node, Parser};

use crate::refs::{FileRef, MAX_REFS_PER_FILE};
use crate::symbols::{Lang, Symbol, SymbolExtractor, SymbolKind};

/// Teto de profundidade da caminhada (sanidade contra arvore patologica).
const MAX_DEPTH: usize = 64;
/// Tamanho maximo da assinatura guardada no simbolo.
const MAX_SIG: usize = 160;

/// A gramatica a usar, decidida pela extensao.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Family {
    Go,
    Java,
}

/// Extrator com AST de Go e Java.
pub struct GoJavaAst;

impl SymbolExtractor for GoJavaAst {
    fn langs(&self) -> &'static [Lang] {
        &[Lang::Go, Lang::Java]
    }

    fn extract(&self, path: &str, content: &str) -> Option<Vec<Symbol>> {
        let fam = family(path)?;
        let tree = parse(path, content)?;
        let src = content.as_bytes();
        let mut out: Vec<Symbol> = Vec::new();
        {
            let mut c = Collector { src, out: &mut out };
            match fam {
                Family::Go => c.walk_go(tree.root_node()),
                Family::Java => c.java_children(tree.root_node(), 0),
            }
        }
        out.sort_by_key(|s| s.line);
        Some(out)
    }
}

fn family(path: &str) -> Option<Family> {
    let ext = path.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
    match ext.as_str() {
        "go" => Some(Family::Go),
        "java" => Some(Family::Java),
        _ => None,
    }
}

fn language_for(path: &str) -> Option<Language> {
    match family(path)? {
        Family::Go => Some(tree_sitter_go::LANGUAGE.into()),
        Family::Java => Some(tree_sitter_java::LANGUAGE.into()),
    }
}

/// Faz o parse. `None` = nao faz parse (sintaxe invalida) ou extensao sem gramatica.
fn parse(path: &str, content: &str) -> Option<tree_sitter::Tree> {
    let lang = language_for(path)?;
    let mut parser = Parser::new();
    parser.set_language(&lang).ok()?;
    let tree = parser.parse(content, None)?;
    if tree.root_node().has_error() {
        return None;
    }
    Some(tree)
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

/// Primeiro identificador do texto (`ArrayList<String>` -> `ArrayList`).
fn leading_ident(raw: &str) -> &str {
    let end = raw
        .find(|c: char| !(c.is_alphanumeric() || c == '_'))
        .unwrap_or(raw.len());
    &raw[..end]
}

// ---------------------------------------------------------------------------
// Simbolos
// ---------------------------------------------------------------------------

struct Collector<'a> {
    src: &'a [u8],
    out: &'a mut Vec<Symbol>,
}

impl Collector<'_> {
    /// Go: so' o topo do arquivo vira simbolo (`func`, `type`). Corpo de funcao
    /// nunca e' percorrido, entao `func_literal` anonimo nao polui o outline.
    fn walk_go(&mut self, root: Node) {
        let mut cursor = root.walk();
        for child in root.children(&mut cursor) {
            match child.kind() {
                "function_declaration" => {
                    self.push(child, SymbolKind::Function);
                }
                "method_declaration" => {
                    self.push(child, SymbolKind::Method);
                }
                "type_declaration" => {
                    let mut c2 = child.walk();
                    for spec in child.children(&mut c2) {
                        match spec.kind() {
                            "type_spec" => {
                                let kind = match spec.child_by_field_name("type").map(|t| t.kind())
                                {
                                    Some("interface_type") => SymbolKind::Trait,
                                    _ => SymbolKind::Struct,
                                };
                                self.push(spec, kind);
                            }
                            "type_alias" => {
                                self.push(spec, SymbolKind::Trait);
                            }
                            _ => {}
                        }
                    }
                }
                _ => {}
            }
        }
    }

    /// Java: desce **so'** pelos corpos de tipo. Classe local dentro de metodo e
    /// campo nao entram no outline.
    fn java_children(&mut self, container: Node, depth: usize) {
        if depth > MAX_DEPTH {
            return;
        }
        let mut cursor = container.walk();
        for child in container.children(&mut cursor) {
            if !child.is_named() {
                continue;
            }
            let found = match child.kind() {
                "method_declaration"
                | "constructor_declaration"
                | "compact_constructor_declaration" => Some((SymbolKind::Method, false)),
                "class_declaration" | "record_declaration" => Some((SymbolKind::Class, true)),
                "interface_declaration" | "annotation_type_declaration" => {
                    Some((SymbolKind::Trait, true))
                }
                "enum_declaration" => Some((SymbolKind::Enum, true)),
                // `enum` guarda os membros num filho proprio.
                "enum_body_declarations" => {
                    self.java_children(child, depth + 1);
                    None
                }
                _ => None,
            };
            if let Some((kind, is_type)) = found {
                if self.push(child, kind) && is_type {
                    if let Some(body) = child.child_by_field_name("body") {
                        self.java_children(body, depth + 1);
                    }
                }
            }
        }
    }

    /// Registra o no como simbolo. A linha e a do **nome**: em Java a declaracao
    /// comeca nas anotacoes (`@Override`), que nao sao o simbolo.
    fn push(&mut self, node: Node, kind: SymbolKind) -> bool {
        let Some(name_node) = node.child_by_field_name("name") else {
            return false;
        };
        let name = text(name_node, self.src).to_string();
        let Some(first) = name.chars().next() else {
            return false;
        };
        if !(first.is_alphabetic() || first == '_') {
            return false;
        }
        let line = line_of(name_node);
        let end_line = end_line_of(node).max(line);
        self.out.push(Symbol {
            name,
            kind,
            line,
            end_line,
            signature: self.line_text(line).trim().chars().take(MAX_SIG).collect(),
            doc: self.doc_of(node),
        });
        true
    }

    fn line_text(&self, line: u32) -> &str {
        let s = std::str::from_utf8(self.src).unwrap_or("");
        s.lines().nth(line.saturating_sub(1) as usize).unwrap_or("")
    }

    /// Comentario imediatamente acima (`//` ou `/* */`). A partir da primeira tag
    /// (`@param`, `@return`) o `doc` para: isso e' ficha de contrato, nao descricao.
    fn doc_of(&self, node: Node) -> String {
        let mut parts: Vec<String> = Vec::new();
        let mut sib = node.prev_named_sibling();
        while let Some(s) = sib {
            if !matches!(s.kind(), "comment" | "line_comment" | "block_comment") {
                break;
            }
            let raw = text(s, self.src);
            if let Some(rest) = raw.strip_prefix("//") {
                let t = rest.trim();
                if t.starts_with('@') {
                    break;
                }
                parts.push(t.to_string());
            } else if let Some(rest) = raw.strip_prefix("/*") {
                let body = rest.trim_end_matches('/').trim_end_matches('*');
                for l in body.lines() {
                    let l = l.trim().trim_start_matches('*').trim();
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

/// Referencias do arquivo Go/Java: chamadas (`baz()`, `obj.qux()`, `new Foo()`) e
/// acessos qualificados (`obj.valor`). `None` quando o arquivo nao faz parse.
pub fn refs(path: &str, content: &str) -> Option<Vec<FileRef>> {
    let fam = family(path)?;
    let tree = parse(path, content)?;
    let src = content.as_bytes();
    let mut r = Refs {
        src,
        out: Vec::new(),
        seen: BTreeSet::new(),
    };
    r.walk(tree.root_node(), 0, fam);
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

    /// Callee do Go: `foo` ou `obj.foo` (o segmento final).
    fn go_callee(&mut self, node: Node, line: u32, call: bool) {
        match node.kind() {
            "identifier" => {
                let n = text(node, self.src).to_string();
                self.push(&n, line, call);
            }
            "selector_expression" => {
                if let Some(f) = node.child_by_field_name("field") {
                    let n = text(f, self.src).to_string();
                    self.push(&n, line_of(f), call);
                }
            }
            _ => {}
        }
    }

    fn walk(&mut self, node: Node, depth: usize, fam: Family) {
        if depth > MAX_DEPTH {
            return;
        }
        match (fam, node.kind()) {
            // --- Go ---
            (Family::Go, "call_expression") => {
                if let Some(f) = node.child_by_field_name("function") {
                    self.go_callee(f, line_of(f), true);
                }
            }
            (Family::Go, "selector_expression") => {
                if let Some(f) = node.child_by_field_name("field") {
                    let n = text(f, self.src).to_string();
                    self.push(&n, line_of(f), false);
                }
            }
            // --- Java ---
            (Family::Java, "method_invocation") => {
                if let Some(n) = node.child_by_field_name("name") {
                    let name = text(n, self.src).to_string();
                    self.push(&name, line_of(n), true);
                }
            }
            (Family::Java, "object_creation_expression") => {
                if let Some(t) = node.child_by_field_name("type") {
                    // `new ArrayList<String>()`: o nome e o primeiro identificador.
                    let name = leading_ident(text(t, self.src)).to_string();
                    self.push(&name, line_of(t), true);
                }
            }
            (Family::Java, "field_access") => {
                if let Some(f) = node.child_by_field_name("field") {
                    let n = text(f, self.src).to_string();
                    self.push(&n, line_of(f), false);
                }
            }
            _ => {}
        }
        let mut cursor = node.walk();
        for child in node.children(&mut cursor) {
            if child.is_named() {
                self.walk(child, depth + 1, fam);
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

    // ----- Go -----

    #[test]
    fn go_funcao_metodo_e_type_com_linha_do_ast() {
        let src = "package main\n\nfunc Soma(a int, b int) int {\n\treturn a + b\n}\n\nfunc (c *Conta) Saldo() int {\n\treturn c.valor\n}\n";
        let syms = GoJavaAst.extract("a.go", src).expect("go valido faz parse");
        assert_eq!(
            nomes(&syms),
            vec![
                ("Soma", SymbolKind::Function),
                ("Saldo", SymbolKind::Method)
            ],
            "{syms:?}"
        );
        assert_eq!((syms[0].line, syms[0].end_line), (3, 5));
        assert_eq!((syms[1].line, syms[1].end_line), (7, 9), "{:?}", syms[1]);
        assert_eq!(syms[1].signature, "func (c *Conta) Saldo() int {");
    }

    #[test]
    fn go_struct_vira_struct_e_interface_vira_trait() {
        let src = "package main\n\ntype Conta struct {\n\tValor int\n}\n\ntype Leitor interface {\n\tLe() int\n}\n\ntype Id = string\n";
        let syms = GoJavaAst.extract("a.go", src).unwrap();
        assert_eq!(
            nomes(&syms),
            vec![
                ("Conta", SymbolKind::Struct),
                ("Leitor", SymbolKind::Trait),
                ("Id", SymbolKind::Trait),
            ],
            "{syms:?}"
        );
    }

    #[test]
    fn go_comentario_e_string_nao_geram_simbolo() {
        let src = "package main\n\n// func Falsa() {}\nvar s = \"func Tambem() {}\"\n\n// Real soma dois numeros.\nfunc Real() int {\n\treturn 1\n}\n";
        let syms = GoJavaAst.extract("a.go", src).unwrap();
        let ns: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(ns, vec!["Real"], "so o que existe de verdade: {syms:?}");
        assert_eq!(syms[0].doc, "Real soma dois numeros.");
        assert_eq!(syms[0].line, 7, "o comentario nao desloca a linha");
    }

    #[test]
    fn go_funcao_anonima_nao_entra_no_outline() {
        let src = "package main\n\nfunc Fora() {\n\tf := func() int { return 1 }\n\t_ = f\n}\n";
        let syms = GoJavaAst.extract("a.go", src).unwrap();
        let ns: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(ns, vec!["Fora"], "{syms:?}");
    }

    #[test]
    fn go_sintaxe_invalida_devolve_none() {
        assert!(GoJavaAst
            .extract("a.go", "package main\nfunc quebrada( {\n")
            .is_none());
        assert!(refs("a.go", "package main\nfunc ( {").is_none());
    }

    // ----- Java -----

    #[test]
    fn java_classe_metodo_e_construtor_com_linha() {
        let src = "public class Conta {\n    private int valor;\n\n    public Conta(int v) {\n        this.valor = v;\n    }\n\n    public int saldo() {\n        return valor;\n    }\n}\n";
        let syms = GoJavaAst
            .extract("Conta.java", src)
            .expect("java valido faz parse");
        assert_eq!(
            nomes(&syms),
            vec![
                ("Conta", SymbolKind::Class),
                ("Conta", SymbolKind::Method),
                ("saldo", SymbolKind::Method),
            ],
            "{syms:?}"
        );
        assert_eq!((syms[0].line, syms[0].end_line), (1, 11));
        assert_eq!(syms[2].line, 8, "{:?}", syms[2]);
    }

    #[test]
    fn java_interface_enum_e_record() {
        let src = "public interface Leitor {\n    int le();\n}\n\npublic enum Cor {\n    VERMELHO;\n}\n\npublic record Ponto(int x, int y) {}\n";
        let syms = GoJavaAst.extract("Tipos.java", src).unwrap();
        assert_eq!(
            nomes(&syms),
            vec![
                ("Leitor", SymbolKind::Trait),
                ("le", SymbolKind::Method),
                ("Cor", SymbolKind::Enum),
                ("Ponto", SymbolKind::Class),
            ],
            "{syms:?}"
        );
    }

    #[test]
    fn java_anotacao_nao_desloca_a_linha() {
        let src = "public class A {\n    @Override\n    public String toString() {\n        return \"x\";\n    }\n}\n";
        let syms = GoJavaAst.extract("A.java", src).unwrap();
        let m = syms
            .iter()
            .find(|s| s.name == "toString")
            .expect("metodo no outline");
        assert_eq!(
            m.line, 3,
            "a linha e' a do nome, nao a do `@Override`: {syms:?}"
        );
        assert_eq!(m.signature, "public String toString() {");
    }

    #[test]
    fn java_classe_aninhada_entra_e_classe_local_nao() {
        let src = "class Fora {\n    class Dentro {\n        void m() {}\n    }\n\n    void usa() {\n        class Local {}\n    }\n}\n";
        let syms = GoJavaAst.extract("B.java", src).unwrap();
        let ns: Vec<&str> = syms.iter().map(|s| s.name.as_str()).collect();
        assert!(ns.contains(&"Dentro"), "classe aninhada entra: {syms:?}");
        assert!(
            !ns.contains(&"Local"),
            "classe local em metodo nao entra: {syms:?}"
        );
        assert!(ns.contains(&"m") && ns.contains(&"usa"));
    }

    #[test]
    fn java_doc_do_comentario_de_bloco() {
        let src = "/**\n * Soma dois numeros.\n * @param a primeiro\n */\npublic class Soma {\n}\n";
        let syms = GoJavaAst.extract("Soma.java", src).unwrap();
        assert_eq!(
            syms[0].doc, "Soma dois numeros.",
            "a tag encerra a descricao: {syms:?}"
        );
        assert_eq!(syms[0].line, 5);
    }

    #[test]
    fn java_sintaxe_invalida_devolve_none() {
        assert!(GoJavaAst
            .extract("A.java", "public class A {\n  void m( {\n")
            .is_none());
        assert!(refs("A.java", "public class {").is_none());
    }

    #[test]
    fn kt_e_outra_linguagem_sem_gramatica_aqui() {
        // `Lang::Java` cobre `.kt`, mas Go/Java nao tem gramatica para Kotlin:
        // devolve `None` para o chamador cair no scanner lexico.
        assert!(GoJavaAst.extract("Main.kt", "fun main() {}\n").is_none());
    }

    // ----- Referencias -----

    #[test]
    fn go_refs_pegam_chamada_e_metodo_qualificado() {
        let src = "package main\n\nfunc usa() {\n\tx := monta(1)\n\ty := obj.Calcula()\n\treturn x + y\n}\n";
        let refs = refs("a.go", src).expect("parseia");
        let ns: Vec<(&str, bool)> = refs.iter().map(|r| (r.name.as_str(), r.call)).collect();
        assert!(ns.contains(&("monta", true)), "chamada direta: {refs:?}");
        assert!(ns.contains(&("Calcula", true)), "metodo chamado: {refs:?}");
        assert!(
            !refs.iter().any(|r| r.name == "usa"),
            "declaracao nao e uso: {refs:?}"
        );
    }

    #[test]
    fn go_refs_nao_leem_comentario_nem_string() {
        let src = "package main\n\n// falsa()\nvar s = \"tambem()\"\n\nfunc real() { monta() }\n";
        let refs = refs("a.go", src).unwrap();
        let ns: Vec<&str> = refs.iter().map(|r| r.name.as_str()).collect();
        assert!(!ns.contains(&"falsa"), "comentario: {refs:?}");
        assert!(!ns.contains(&"tambem"), "string: {refs:?}");
        assert!(ns.contains(&"monta"), "chamada de verdade: {refs:?}");
    }

    #[test]
    fn java_refs_pegam_chamada_criacao_e_campo() {
        let src = "class A {\n    int usa() {\n        int x = monta(1);\n        int y = obj.calcula();\n        B b = new B();\n        return obj.valor + x + y;\n    }\n}\n";
        let refs = refs("A.java", src).expect("parseia");
        let ns: Vec<(&str, bool)> = refs.iter().map(|r| (r.name.as_str(), r.call)).collect();
        assert!(ns.contains(&("monta", true)), "chamada direta: {refs:?}");
        assert!(ns.contains(&("calcula", true)), "metodo chamado: {refs:?}");
        assert!(
            ns.contains(&("B", true)),
            "new conta como chamada: {refs:?}"
        );
        assert!(
            ns.contains(&("valor", false)),
            "acesso qualificado: {refs:?}"
        );
    }

    #[test]
    fn java_refs_nao_leem_comentario_nem_string() {
        let src = "class A {\n    // falsa();\n    String s = \"tambem()\";\n    void real() { monta(); }\n}\n";
        let refs = refs("A.java", src).unwrap();
        let ns: Vec<&str> = refs.iter().map(|r| r.name.as_str()).collect();
        assert!(!ns.contains(&"falsa"), "comentario: {refs:?}");
        assert!(!ns.contains(&"tambem"), "string: {refs:?}");
        assert!(ns.contains(&"monta"), "chamada de verdade: {refs:?}");
    }
}
