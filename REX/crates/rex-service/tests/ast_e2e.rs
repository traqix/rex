//! F7.9 (ADR-022): o indice usa AST real para Rust.
//!
//! O que este teste prova, de ponta a ponta:
//! 1. arquivos `.rs` validos sao parseados por `syn` (`stats.ast_files` conta);
//! 2. o cabecalho de `impl` **nao** entra como simbolo (o lexico entrava);
//! 3. codigo dentro de comentario de bloco nao vira simbolo;
//! 4. Rust que **nao compila** cai no scanner lexico sem perder o arquivo;
//! 5. `ast` viaja no cache em disco (2a varredura nao re-parseia nada).

use std::path::PathBuf;

fn temp(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-ast-e2e-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    dir
}

#[test]
fn indice_le_rust_com_ast_e_nao_com_lexico() {
    let dir = temp("basic");
    std::fs::write(
        dir.join("src/lib.rs"),
        "pub struct S;\n\nimpl S {\n    pub fn novo() -> Self { S }\n}\n\n/*\nfn falsa() {}\n*/\npub fn real() {}\n",
    )
    .unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.source_files, 1);
    assert_eq!(idx.stats.ast_files, 1, "o .rs valido foi parseado por syn");

    let file = idx.file("src/lib.rs").expect("indexado");
    assert!(file.ast, "a entrada marca AST");
    let nomes: Vec<&str> = file.symbols.iter().map(|s| s.name.as_str()).collect();
    assert_eq!(
        nomes,
        vec!["S", "novo", "real"],
        "sem `impl S` e sem `falsa`: {nomes:?}"
    );
    let novo = file.symbols.iter().find(|s| s.name == "novo").unwrap();
    assert_eq!(
        novo.kind,
        rex_index::SymbolKind::Method,
        "fn dentro de impl e metodo"
    );
    assert_eq!(
        (novo.line, novo.end_line),
        (4, 4),
        "linhas vem do span: {novo:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn rust_invalido_cai_no_lexico_sem_perder_o_arquivo() {
    let dir = temp("broken");
    std::fs::write(dir.join("src/quebrado.rs"), "pub fn quebrada( { \n").unwrap();
    std::fs::write(dir.join("src/ok.rs"), "pub fn inteira() {}\n").unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.source_files, 2, "os dois arquivos entram");
    assert_eq!(idx.stats.ast_files, 1, "so o valido teve AST");
    let quebrado = idx.file("src/quebrado.rs").unwrap();
    assert!(!quebrado.ast, "marcado como lexico");
    assert_eq!(quebrado.symbols.len(), 1, "o lexico ainda acha a funcao");
    assert_eq!(quebrado.symbols[0].name, "quebrada");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn ast_e_marcado_atravessa_o_cache_em_disco() {
    let dir = temp("cache");
    std::fs::write(dir.join("src/lib.rs"), "pub fn a() {}\npub fn b() {}\n").unwrap();

    let (idx, d1, cache) = rex_index::Index::build_with_cache(&dir, None);
    assert_eq!(d1.parsed, 1);
    assert_eq!(idx.stats.ast_files, 1);

    let (idx2, d2, _) = rex_index::Index::build_with_cache(&dir, Some(&cache));
    assert_eq!(d2.parsed, 0, "nada mudou: {d2:?}");
    assert_eq!(idx2.stats.ast_files, 1, "o ast sobrevive ao cache");
    assert!(idx2.file("src/lib.rs").unwrap().ast);
    assert_eq!(idx2.stats.symbols, 2);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn outras_linguagens_continuam_lexicas() {
    let dir = temp("py");
    // Rust, Python, JS/TS, Go e Java tem AST (ADR-022/024/032/033); sobra Kotlin,
    // que cai em `Lang::Java` mas nao tem gramatica.
    std::fs::write(dir.join("src/a.py"), "def alpha():\n    pass\n").unwrap();
    std::fs::write(dir.join("src/a.js"), "function alpha() {}\n").unwrap();
    std::fs::write(dir.join("src/a.go"), "package main\n\nfunc alpha() {}\n").unwrap();
    std::fs::write(dir.join("src/Main.kt"), "fun main() {}\n").unwrap();
    let idx = rex_index::Index::build(&dir).unwrap();
    assert!(idx.file("src/a.py").unwrap().ast, "python vem do AST");
    assert!(
        idx.file("src/a.js").unwrap().ast,
        "javascript agora vem do AST"
    );
    assert!(
        idx.file("src/a.go").unwrap().ast,
        "go agora vem do AST (ADR-033)"
    );
    assert!(
        !idx.file("src/Main.kt").unwrap().ast,
        "kotlin segue scanner lexico"
    );
    assert_eq!(
        idx.stats.ast_files, 3,
        "py, js e go contaram como AST: {:?}",
        idx.stats
    );
    assert_eq!(idx.file("src/a.py").unwrap().symbols.len(), 1);
    let _ = std::fs::remove_dir_all(&dir);
}
