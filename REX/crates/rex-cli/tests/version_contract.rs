//! Contrato de versao e de empacotamento (ADR-026).
//!
//! Uma versão única (`REX/Cargo.toml` -> `[workspace.package].version`) precisa valer
//! para a CLI, para o app Tauri e para o instalador. Sem este teste, um `0.1.0`
//! esquecido no `tauri.conf.json` gera um instalador com versao errada e ninguém vê.

use std::path::{Path, PathBuf};

fn root() -> PathBuf {
    // crates/rex-cli -> REX
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .and_then(|p| p.parent())
        .expect("raiz do workspace")
        .to_path_buf()
}

fn read(rel: &str) -> String {
    let p = root().join(rel);
    std::fs::read_to_string(&p).unwrap_or_else(|e| panic!("nao li {}: {e}", p.display()))
}

/// Primeiro `version = "x"` do texto (suficiente: os manifestos põem o campo
/// no topo; o `rex-desktop/Cargo.toml` tem um só).
fn first_version(text: &str) -> Option<String> {
    for line in text.lines() {
        let t = line.trim();
        if let Some(rest) = t.strip_prefix("version") {
            let rest = rest.trim_start_matches(' ').trim_start_matches('=').trim();
            if let Some(v) = rest.strip_prefix('"').and_then(|r| r.split('"').next()) {
                return Some(v.to_string());
            }
        }
    }
    None
}

#[test]
fn versao_da_cli_bate_com_o_workspace() {
    let ws = first_version(&read("Cargo.toml")).expect("versao do workspace");
    let cli_crate = env!("CARGO_PKG_VERSION");
    assert_eq!(
        ws, cli_crate,
        "Cargo.toml do workspace e crate rex-cli divergem"
    );
}

#[test]
fn versao_do_app_tauri_bate_com_o_workspace() {
    let ws = first_version(&read("Cargo.toml")).expect("versao do workspace");
    let conf = read("apps/rex-desktop/tauri.conf.json");
    let json: serde_json::Value = serde_json::from_str(&conf).expect("tauri.conf.json valido");
    let v = json["version"]
        .as_str()
        .expect("campo version no tauri.conf.json");
    assert_eq!(ws, v, "tauri.conf.json e workspace divergem");
    let app = first_version(&read("apps/rex-desktop/Cargo.toml")).expect("versao do app");
    assert_eq!(ws, app, "Cargo.toml do app e workspace divergem");
}

#[test]
fn icones_declarados_no_bundle_existem() {
    let json: serde_json::Value =
        serde_json::from_str(&read("apps/rex-desktop/tauri.conf.json")).expect("json");
    let icons = json["bundle"]["icon"].as_array().expect("bundle.icon");
    assert!(!icons.is_empty());
    for icon in icons {
        let rel = icon.as_str().expect("caminho de icone");
        let p = root().join("apps/rex-desktop").join(rel);
        assert!(
            p.exists(),
            "icone ausente: {} (rode icons/make-icons.ps1)",
            p.display()
        );
    }
    // macOS exige .icns e Windows .ico no mesmo bundle.
    let names: Vec<String> = icons
        .iter()
        .filter_map(|v| v.as_str().map(String::from))
        .collect();
    assert!(
        names.iter().any(|n| n.ends_with(".icns")),
        "falta o .icns do macOS"
    );
    assert!(
        names.iter().any(|n| n.ends_with(".ico")),
        "falta o .ico do Windows"
    );
}

#[test]
fn metadados_do_instalador_estao_preenchidos() {
    let json: serde_json::Value =
        serde_json::from_str(&read("apps/rex-desktop/tauri.conf.json")).expect("json");
    let b = &json["bundle"];
    for campo in [
        "publisher",
        "copyright",
        "category",
        "shortDescription",
        "longDescription",
    ] {
        let v = b[campo].as_str().unwrap_or("");
        assert!(!v.is_empty(), "bundle.{campo} vazio");
    }
    assert_eq!(b["active"].as_bool(), Some(true));
    // licenseFile tem de apontar para um arquivo real (o NSIS/WiX embute).
    let lic = b["licenseFile"].as_str().expect("bundle.licenseFile");
    let p = root().join("apps/rex-desktop").join(lic);
    assert!(p.exists(), "LICENSE ausente em {}", p.display());
    assert!(
        std::fs::read_to_string(&p).unwrap().contains("MIT"),
        "LICENSE nao e MIT"
    );
}

#[test]
fn config_por_plataforma_e_json_valido() {
    for rel in [
        "apps/rex-desktop/tauri.windows.conf.json",
        "apps/rex-desktop/tauri.macos.conf.json",
    ] {
        let raw = read(rel);
        let json: serde_json::Value =
            serde_json::from_str(&raw).unwrap_or_else(|e| panic!("{rel} nao e JSON valido: {e}"));
        assert!(json["bundle"].is_object(), "{rel} sem secao bundle");
    }
}

#[test]
fn script_de_empacotamento_existe_e_nao_reinventa_o_build() {
    let ps = read("scripts/package.ps1");
    assert!(ps.contains("cargo @argsBuild"), "nao chama cargo build");
    assert!(ps.contains("tauri'"), "nao chama cargo tauri build");
    assert!(ps.contains("version"), "nao confere a versao");
}
