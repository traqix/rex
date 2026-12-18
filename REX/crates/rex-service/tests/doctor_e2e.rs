//! `rex doctor` de ponta a ponta (ADR-034): o diagnostico ve o workspace real,
//! cobre as cinco linguagens com AST e nunca vaza a chave no texto nem no JSON.

use std::path::PathBuf;

use rex_core::RexConfig;
use rex_service::{diagnose_with, Doctor, Level};

fn ws(nome: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-doctor-e2e-{nome}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).expect("criar workspace");
    dir
}

/// Ambiente falso: chave presente, nada mais. Evita mexer no `std::env` global.
fn com_chave(chave: &'static str) -> impl Fn(&[&str]) -> Option<String> {
    move |names: &[&str]| {
        if names
            .iter()
            .any(|n| *n == "REX_API_KEY" || *n == "OPENROUTER_API_KEY")
        {
            Some(chave.to_string())
        } else {
            None
        }
    }
}

fn check<'a>(doc: &'a Doctor, name: &str) -> &'a rex_service::doctor::Check {
    doc.checks
        .iter()
        .find(|c| c.name == name)
        .unwrap_or_else(|| {
            panic!(
                "linha {name} ausente: {:?}",
                doc.checks.iter().map(|c| &c.name).collect::<Vec<_>>()
            )
        })
}

#[test]
fn diagnostico_cobre_as_cinco_linguagens_com_ast() {
    let dir = ws("cinco");
    std::fs::write(dir.join("a.rs"), "pub fn alpha() {}\n").unwrap();
    std::fs::write(dir.join("b.py"), "def beta():\n    return 1\n").unwrap();
    std::fs::write(
        dir.join("c.ts"),
        "export function gama(): number { return 1; }\n",
    )
    .unwrap();
    std::fs::write(dir.join("d.go"), "package main\n\nfunc delta() {}\n").unwrap();
    std::fs::write(dir.join("E.java"), "class E { void eps() {} }\n").unwrap();

    let doc = diagnose_with(
        &RexConfig::new(&dir),
        &com_chave("sk-or-v1-0123456789abcdef"),
    );

    // Um workspace com as cinco linguagens-fonte e saudavel: nenhum aviso, nenhuma falha.
    assert!(doc.healthy, "esperava saudavel: {:?}", doc.problems());
    assert_eq!(doc.fails, 0, "{:?}", doc.problems());
    assert_eq!(doc.warns, 0, "{:?}", doc.problems());

    let linguagens = ["rust", "python", "js", "go", "java"];
    let ast: Vec<&str> = doc
        .checks
        .iter()
        .filter(|c| c.name.starts_with("ast."))
        .map(|c| c.name.as_str())
        .collect();
    for lang in linguagens {
        let name = format!("ast.{lang}");
        assert!(ast.contains(&name.as_str()), "faltou {name}: {ast:?}");
        let c = check(&doc, &name);
        assert_eq!(c.value, "1/1", "{name}: {}", c.value);
        assert_eq!(c.level, Level::Ok, "{name}: {:?}", c.level);
        assert!(c.hint.is_none(), "saudavel nao pede acao: {c:?}");
    }

    let arquivos = check(&doc, "arquivos");
    assert_eq!(arquivos.level, Level::Ok);
    assert!(arquivos.value.contains("5 fonte(s)"), "{}", arquivos.value);
    assert!(arquivos.value.contains("simbolo(s)"), "{}", arquivos.value);
    assert!(
        arquivos.value.contains("referencia(s)"),
        "{}",
        arquivos.value
    );
    // A dica do indice so aparece quando falta arquivo-fonte — nao num indice saudavel.
    assert!(arquivos.hint.is_none(), "{arquivos:?}");
}

#[test]
fn json_do_doctor_nao_vaza_a_chave() {
    let dir = ws("json");
    std::fs::write(dir.join("a.rs"), "pub fn alpha() {}\n").unwrap();
    let chave = "sk-or-v1-0123456789abcdef0123456789";
    let doc = diagnose_with(&RexConfig::new(&dir), &com_chave(chave));

    let json = serde_json::to_string(&doc).expect("serializa");
    assert!(!json.contains("0123456789abcdef"), "chave vazou: {json}");
    assert!(json.contains("\"healthy\":true"), "{json}");
    assert!(json.contains("\"ast.rust\""), "{json}");
    // O valor mascarado aparece, para o relatorio nao ficar cego.
    let api = check(&doc, "api_key");
    assert!(api.value.contains('…'), "{}", api.value);
    assert!(api.value.contains("(35 chars)"), "{}", api.value);
    assert!(
        api.value.contains("REX_API_KEY"),
        "esperava a origem: {}",
        api.value
    );
}

#[test]
fn workspace_sem_fonte_avisa_sem_falhar() {
    let dir = ws("vazio");
    std::fs::write(dir.join("leiame.txt"), "so texto\n").unwrap();
    let doc = diagnose_with(
        &RexConfig::new(&dir),
        &com_chave("sk-or-v1-0123456789abcdef"),
    );

    let arquivos = check(&doc, "arquivos");
    assert_eq!(arquivos.level, Level::Warn, "{arquivos:?}");
    assert!(
        arquivos.hint.as_deref().unwrap_or("").contains("--root"),
        "esperava dica apontando --root: {arquivos:?}"
    );
    assert!(doc.healthy, "aviso nao e falha: {:?}", doc.problems());
    assert!(doc.warns >= 1);
}

#[test]
fn relatorio_em_texto_traz_gravidade_e_dica() {
    let dir = ws("texto");
    let doc = diagnose_with(&RexConfig::new(&dir), &|_| None);
    let txt = doc.render();
    assert!(txt.contains("[falha] modelo.api_key"), "{txt}");
    assert!(txt.contains("REX_API_KEY"), "{txt}");
    assert!(!doc.healthy);
}
