//! F7.15 (ADR-032): JS/TS passa a ter AST real (`tree-sitter`).
//!
//! O que este teste prova, de ponta a ponta:
//! 1. `.js`/`.ts`/`.tsx` validos sao parseados (`stats.ast_files` conta);
//! 2. `const`/`let` de verdade e `arrow function` viram `Function`, nao `Const`;
//! 3. funcao aninhada dentro de funcao nao polui o outline (o lexico entrava);
//! 4. `interface`/`type`/`enum` do TypeScript entram como `Trait`/`Const`/`Enum`;
//! 5. JS com sintaxe quebrada cai no scanner lexico sem perder o arquivo;
//! 6. as referencias saem do AST: chamada, metodo e `new` contam; comentario e
//!    string nao; e o grafo de impacto acha quem usa o simbolo do `.js`.

use std::path::PathBuf;

fn temp(tag: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-js-ast-e2e-{tag}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("src")).unwrap();
    dir
}

#[test]
fn indice_le_js_com_ast_e_nao_com_lexico() {
    let dir = temp("basic");
    std::fs::write(
        dir.join("src/app.js"),
        "// function falsa() {}\nfunction soma(a, b) {\n  return a + b;\n}\n\nconst dobro = (x) => x * 2;\n\nclass Caixa {\n  abrir() {\n    function dentro() {}\n    return soma(1, 2);\n  }\n}\n",
    )
    .unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.source_files, 1);
    assert_eq!(
        idx.stats.ast_files, 1,
        "o .js valido foi parseado pelo tree-sitter"
    );

    let file = idx.file("src/app.js").expect("indexado");
    assert!(file.ast, "a entrada marca AST");
    let nomes: Vec<(&str, rex_index::SymbolKind)> = file
        .symbols
        .iter()
        .map(|s| (s.name.as_str(), s.kind))
        .collect();
    assert_eq!(
        nomes,
        vec![
            ("soma", rex_index::SymbolKind::Function),
            ("dobro", rex_index::SymbolKind::Function),
            ("Caixa", rex_index::SymbolKind::Class),
            ("abrir", rex_index::SymbolKind::Method),
        ],
        "sem `falsa` (comentario) e sem `dentro` (aninhada): {nomes:?}"
    );
    let soma = &file.symbols[0];
    assert_eq!(
        (soma.line, soma.end_line),
        (2, 4),
        "linhas vem do AST: {soma:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn typescript_ve_interface_tipo_e_enum() {
    let dir = temp("ts");
    std::fs::write(
        dir.join("src/tipos.ts"),
        "export interface Opcoes {\n  a: number;\n}\n\nexport type Id = string;\n\nexport enum Cor {\n  Vermelho,\n}\n\nexport async function carrega(o: Opcoes): Promise<Id> {\n  return \"x\";\n}\n",
    )
    .unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.ast_files, 1);
    let file = idx.file("src/tipos.ts").unwrap();
    let nomes: Vec<(&str, rex_index::SymbolKind)> = file
        .symbols
        .iter()
        .map(|s| (s.name.as_str(), s.kind))
        .collect();
    assert_eq!(
        nomes,
        vec![
            ("Opcoes", rex_index::SymbolKind::Trait),
            ("Id", rex_index::SymbolKind::Const),
            ("Cor", rex_index::SymbolKind::Enum),
            ("carrega", rex_index::SymbolKind::Function),
        ],
        "{nomes:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn js_quebrado_cai_no_lexico_sem_perder_o_arquivo() {
    let dir = temp("broken");
    std::fs::write(dir.join("src/quebrado.js"), "function quebrada( {\n").unwrap();
    std::fs::write(dir.join("src/ok.js"), "function inteira() {}\n").unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.source_files, 2, "os dois arquivos entram");
    assert_eq!(
        idx.stats.ast_files, 1,
        "so o valido teve AST: {:?}",
        idx.stats
    );
    let quebrado = idx.file("src/quebrado.js").unwrap();
    assert!(!quebrado.ast, "marcado como lexico");
    assert!(!quebrado.symbols.is_empty(), "o lexico ainda acha o que da");
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn referencias_do_js_saem_do_ast_e_alimentam_o_impacto() {
    let dir = temp("refs");
    // `alvo` e' declarado em lib.js e usado (chamada, metodo, new) em app.js.
    std::fs::write(
        dir.join("src/lib.js"),
        "export function alvo() {\n  return 1;\n}\n\nexport class Molde {}\n",
    )
    .unwrap();
    std::fs::write(
        dir.join("src/app.js"),
        "// alvo() em comentario nao conta\nfunction usa() {\n  const s = \"alvo()\";\n  const x = alvo();\n  const m = new Molde();\n  return x + m;\n}\n",
    )
    .unwrap();

    let idx = rex_index::Index::build(&dir).unwrap();
    assert_eq!(idx.stats.ast_files, 2, "os dois .js tem AST");

    let graph = rex_index::RefGraph::build(&idx);
    let impact = graph.impact("alvo", 1);
    let arquivos: Vec<&str> = impact.files.iter().map(|f| f.path.as_str()).collect();
    assert!(
        arquivos.contains(&"src/app.js"),
        "app.js chama `alvo`: {arquivos:?} / {impact:?}"
    );
    let m = graph.impact("Molde", 1);
    let arquivos_m: Vec<&str> = m.files.iter().map(|f| f.path.as_str()).collect();
    assert!(
        arquivos_m.contains(&"src/app.js"),
        "`new Molde()` e' uso: {arquivos_m:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn ast_do_js_atravessa_o_cache_em_disco() {
    let dir = temp("cache");
    std::fs::write(
        dir.join("src/app.js"),
        "function a() {}\nconst b = () => 1;\n",
    )
    .unwrap();

    let (idx, d1, cache) = rex_index::Index::build_with_cache(&dir, None);
    assert_eq!(d1.parsed, 1);
    assert_eq!(idx.stats.ast_files, 1);

    let (idx2, d2, _) = rex_index::Index::build_with_cache(&dir, Some(&cache));
    assert_eq!(d2.parsed, 0, "nada mudou: {d2:?}");
    assert_eq!(idx2.stats.ast_files, 1, "o ast do js sobrevive ao cache");
    assert!(idx2.file("src/app.js").unwrap().ast);
    let _ = std::fs::remove_dir_all(&dir);
}
