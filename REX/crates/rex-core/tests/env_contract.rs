//! Contrato de configuracao por `.env` (ADR-028).
//!
//! Por que existe: o binario `rex` lia tudo por `std::env::var`, mas **nada abria o
//! `.env`**. O sintoma era exatamente este: `REX/.env` com `OPENROUTER_API_KEY` e
//! `MODEL=inclusionai/ling-3.0-flash` e a CLI respondendo
//! "defina REX_API_KEY (ou OPENROUTER_API_KEY) para chamar o modelo".
//!
//! Este teste falha se alguem remover o carregamento ou trocar a precedencia
//! (ambiente real > `.env` > default do codigo).
//!
//! ## Hermeticidade (o que quebrou de verdade)
//!
//! `with_env` tambem carrega o `.env` do **diretorio atual** e do executavel — e o que
//! faz `cargo run -p rex-cli` de uma subpasta achar o `.env` da raiz. Em `cargo test`
//! o cwd e `crates/rex-core`, entao a cadeia de ancestrais acha o `REX/.env` do
//! desenvolvedor e injeta `REX_TURN_CEILING=64` no `std::env` do **processo**. Como
//! variavel de ambiente vence `.env`, o `=7` do diretorio temporario perdia e o teste
//! ficava intermitente (passava sozinho, falhava na suite). A correcao e isolar o
//! ambiente: cada teste limpa as chaves que usa e restaura no fim via [`EnvGuard`]
//! (Drop), em vez de depender do que o `.env` local tem.
//!
//! `std::env` e global ao processo e os testes correm em threads: por isso todos
//! seguram [`ENV_LOCK`] enquanto a chave esta ausente/definida.

use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;

use rex_core::RexConfig;

static SEQ: AtomicUsize = AtomicUsize::new(0);
/// Serializa os testes: `std::env` e global ao processo, e o ambiente vence o `.env`.
static ENV_LOCK: Mutex<()> = Mutex::new(());

fn trava() -> std::sync::MutexGuard<'static, ()> {
    ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

/// Salva o valor atual das chaves, limpa o ambiente e restaura no `Drop`.
///
/// Sem isto, o `REX/.env` do desenvolvedor (carregado pela cadeia do cwd) ou um teste
/// irmao que derrube no meio deixam o processo sujo e a suite vira moeda.
struct EnvGuard(Vec<(String, Option<String>)>);

impl EnvGuard {
    fn limpar(keys: &[&str]) -> Self {
        let mut salvos = Vec::new();
        for key in keys {
            salvos.push((key.to_string(), std::env::var(key).ok()));
            std::env::remove_var(key);
        }
        EnvGuard(salvos)
    }
}

impl Drop for EnvGuard {
    fn drop(&mut self) {
        for (key, valor) in &self.0 {
            match valor {
                Some(v) => std::env::set_var(key, v),
                None => std::env::remove_var(key),
            }
        }
    }
}

/// Diretorio temporario proprio por teste (os testes correm em paralelo).
fn tmpdir(tag: &str) -> PathBuf {
    let n = SEQ.fetch_add(1, Ordering::SeqCst);
    let dir = std::env::temp_dir().join(format!("rex-env-{tag}-{}-{n}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("criar dir");
    dir
}

#[test]
fn with_env_le_o_dotenv_do_workspace() {
    let _trava = trava();
    // Isola do `.env` local: `REX_TURN_CEILING=64` do repositorio nao pode decidir
    // este teste (ver o bloco de hermeticidade no topo).
    let _env = EnvGuard::limpar(&["REX_TURN_CEILING", "REX_WEB", "REX_TESTE_DOTENV"]);

    let dir = tmpdir("leitura");
    // Chaves que ninguem mais define: se o `.env` nao for lido, o teste quebra aqui.
    std::fs::write(
        dir.join(".env"),
        "# comentario\nREX_WEB=off\nREX_TURN_CEILING=7\nREX_TESTE_DOTENV=inclusionai/ling-3.0-flash\n",
    )
    .expect("escrever .env");

    let cfg = RexConfig::new(&dir).with_env();

    assert!(!cfg.web_enabled, "REX_WEB=off do .env nao chegou ao config");
    assert_eq!(
        cfg.effective_turn_ceiling(),
        Some(7),
        "REX_TURN_CEILING do .env"
    );
    assert_eq!(
        std::env::var("REX_TESTE_DOTENV").as_deref(),
        Ok("inclusionai/ling-3.0-flash"),
        "o `.env` tem de virar variavel de ambiente (e o que o cliente le)"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn ambiente_real_vence_o_dotenv() {
    let _trava = trava();
    let _env = EnvGuard::limpar(&["REX_TURN_CEILING"]);

    let dir = tmpdir("precedencia");
    std::fs::write(dir.join(".env"), "REX_TURN_CEILING=7\n").expect("escrever .env");
    // Valor "do processo" tem de ganhar do arquivo.
    std::env::set_var("REX_TURN_CEILING", "9");

    let cfg = RexConfig::new(&dir).with_env();

    assert_eq!(
        cfg.effective_turn_ceiling(),
        Some(9),
        "o ambiente do processo tem de mandar"
    );
    assert_eq!(
        std::env::var("REX_TURN_CEILING").as_deref(),
        Ok("9"),
        "o .env nao pode sobrescrever variavel ja definida"
    );

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn dotenv_e_encontrado_subindo_a_partir_do_workspace() {
    let _trava = trava();
    let _env = EnvGuard::limpar(&["REX_TESTE_ANCESTRAL"]);

    let dir = tmpdir("ancestral");
    let fundo = dir.join("crates").join("rex-core");
    std::fs::create_dir_all(&fundo).expect("criar subdirs");
    std::fs::write(dir.join(".env"), "REX_TESTE_ANCESTRAL=ok\n").expect("escrever .env");

    // Rodar de uma subpasta (como `cargo run -p rex-cli`) nao pode perder o `.env`.
    RexConfig::new(&fundo).with_env();

    assert_eq!(std::env::var("REX_TESTE_ANCESTRAL").as_deref(), Ok("ok"));

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn modelo_do_harness_python_e_aceito_como_alias() {
    let _trava = trava();
    // `MODEL` costuma estar definida na maquina e no `REX/.env`: o guard limpa e
    // restaura os dois nomes, entao a assercao mede so o `.env` deste teste.
    let _env = EnvGuard::limpar(&["MODEL", "REX_MODEL"]);

    let dir = tmpdir("alias");
    // `.env` reaproveitado do harness Python (la a chave e `MODEL`, nao `REX_MODEL`).
    std::fs::write(dir.join(".env"), "MODEL=inclusionai/ling-3.0-flash\n").expect(".env");

    let cfg = RexConfig::new(&dir).with_env();

    // `REX_MODEL` ausente: o `.env` entra por `MODEL`, que e o nome usado no harness.
    assert_eq!(
        cfg.model, "inclusionai/ling-3.0-flash",
        "`MODEL` do .env tem de valer quando REX_MODEL nao existe"
    );

    let _ = std::fs::remove_dir_all(&dir);
}
