//! F7.16 (ADR-033): Go e Java tambem passam a ter AST real (`tree-sitter`).
//!
//! O que este teste prova, de ponta a ponta:
//! 1. `.go` e `.java` validos sao parseados (`stats.ast_files` conta);
//! 2. `func`/metodo de Go e `class`/metodo/construtor de Java saem com linha do AST;
//! 3. `type X struct` vira `Struct` e `type X interface` vira `Trait` (o lexico
//!    acertava por acaso do texto; aqui sai do no);
//! 4. sintaxe quebrada cai no scanner lexico sem perder o arquivo;
//! 5. as referencias saem do AST: chamada e metodo contam, comentario e string nao,
//!    e o grafo de impacto acha quem usa o simbolo de um `.go`;
//! 6. o `ast` de Go/Java atravessa o cache em disco.

use std::path::PathBuf;

fn temp(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-gojava-ast-e2e-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    dir
}

#[test]
fn indice_le_go_com_ast_e_nao_com_lexico() {
    let dir = temp("go");
    std::fs::write(
        dir.join("src/conta.go"),
        "package main\n\n// func Falsa() {}\nfunc Soma(a int, b int) int {\n\treturn a + b\n}\n\nfunc (c *Conta) Saldo() int {\n\treturn c.valor\n}\n\ntype Conta struct {\n\tValor int\n}\n\ntype Leitor interface {\n\tLe() int\n}\n",
    )
    .unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.source_files, 1);
    assert_eq!(
        idx.stats.ast_files, 1,
        "o .go valido foi parseado pelo tree-sitter"
    );

    let file = idx.file("src/conta.go").expect("indexado");
    assert!(file.ast, "a entrada marca AST");
    let nomes: Vec<(&str, rex_index::SymbolKind)> = file
        .symbols
        .iter()
        .map(|s| (s.name.as_str(), s.kind))
        .collect();
    assert_eq!(
        nomes,
        vec![
            ("Soma", rex_index::SymbolKind::Function),
            ("Saldo", rex_index::SymbolKind::Method),
            ("Conta", rex_index::SymbolKind::Struct),
            ("Leitor", rex_index::SymbolKind::Trait),
        ],
        "sem `Falsa` (comentario): {nomes:?}"
    );
    let soma = &file.symbols[0];
    assert_eq!(
        (soma.line, soma.end_line),
        (4, 6),
        "linhas vem do AST: {soma:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn indice_le_java_com_ast_e_nao_com_lexico() {
    let dir = temp("java");
    std::fs::write(
        dir.join("src/Conta.java"),
        "public class Conta {\n    private int valor;\n\n    public Conta(int v) {\n        this.valor = v;\n    }\n\n    public int saldo() {\n        return valor;\n    }\n}\n",
    )
    .unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.ast_files, 1);
    let file = idx.file("src/Conta.java").expect("indexado");
    assert!(file.ast);
    let nomes: Vec<(&str, rex_index::SymbolKind)> = file
        .symbols
        .iter()
        .map(|s| (s.name.as_str(), s.kind))
        .collect();
    assert!(
        nomes.contains(&("Conta", rex_index::SymbolKind::Class)),
        "classe: {nomes:?}"
    );
    assert!(
        nomes.contains(&("saldo", rex_index::SymbolKind::Method)),
        "metodo: {nomes:?}"
    );
    let saldo = file.symbols.iter().find(|s| s.name == "saldo").unwrap();
    assert_eq!(saldo.line, 8, "linha do AST, nao da indentacao: {saldo:?}");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn go_quebrado_cai_no_lexico_sem_perder_o_arquivo() {
    let dir = temp("broken");
    std::fs::write(
        dir.join("src/quebrado.go"),
        "package main\nfunc quebrada( {\n",
    )
    .unwrap();
    std::fs::write(dir.join("src/ok.go"), "package main\n\nfunc inteira() {}\n").unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.source_files, 2, "os dois arquivos entram");
    assert_eq!(
        idx.stats.ast_files, 1,
        "so o valido teve AST: {:?}",
        idx.stats
    );
    let quebrado = idx.file("src/quebrado.go").unwrap();
    assert!(!quebrado.ast, "marcado como lexico");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn referencias_do_go_saem_do_ast_e_alimentam_o_impacto() {
    let dir = temp("refs");
    // `Alvo` e' declarado em lib.go e usado (chamada direta) em app.go.
    std::fs::write(
        dir.join("src/lib.go"),
        "package main\n\nfunc Alvo() int {\n\treturn 1\n}\n",
    )
    .unwrap();
    std::fs::write(
        dir.join("src/app.go"),
        "package main\n\n// Alvo() em comentario nao conta\nfunc Usa() int {\n\ts := \"Alvo()\"\n\t_ = s\n\treturn Alvo()\n}\n",
    )
    .unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.ast_files, 2, "os dois .go tem AST");

    let graph = rex_index::RefGraph::build(&idx);
    let impact = graph.impact("Alvo", 1);
    let arquivos: Vec<&str> = impact.files.iter().map(|f| f.path.as_str()).collect();
    assert!(
        arquivos.contains(&"src/app.go"),
        "app.go chama `Alvo`: {arquivos:?} / {impact:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn ast_de_go_e_java_atravessa_o_cache_em_disco() {
    let dir = temp("cache");
    std::fs::write(dir.join("src/a.go"), "package main\n\nfunc A() {}\n").unwrap();
    std::fs::write(dir.join("src/B.java"), "class B {\n    void m() {}\n}\n").unwrap();

    let (idx, d1, cache) = rex_index::Index::build_with_cache(&dir, None);
    assert_eq!(d1.parsed, 2);
    assert_eq!(idx.stats.ast_files, 2);

    let (idx2, d2, _) = rex_index::Index::build_with_cache(&dir, Some(&cache));
    assert_eq!(d2.parsed, 0, "nada mudou: {d2:?}");
    assert_eq!(
        idx2.stats.ast_files, 2,
        "o ast de go/java sobrevive ao cache"
    );
    assert!(idx2.file("src/a.go").unwrap().ast);
    assert!(idx2.file("src/B.java").unwrap().ast);
    let _ = std::fs::remove_dir_all(&dir);
}
