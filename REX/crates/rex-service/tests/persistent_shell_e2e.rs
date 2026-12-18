//! Fim a fim do shell persistente (F7.4, ADR-017).
//!
//! O que se prova aqui, com `PersistentShell` de verdade e um turno completo:
//! 1. dois `run_command` no mesmo turno usam **um** interpretador (nao dois spawns);
//! 2. o estado do interpretador (variavel de ambiente) sobrevive de um comando ao outro —
//!    prova cabal de que e o mesmo processo;
//! 3. comando que falha nao derruba a sessao: o comando seguinte roda no mesmo processo;
//! 4. o `cwd` continua sendo o do comando (o `cd` de um nao vaza para o seguinte).

use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_core::{LlmResponse, NoNetworkFetcher, RexConfig, ShellRunner, ToolCall};
use rex_llm::scripted::ScriptedLlm;
use rex_tools::pshell::PersistentShell;
use rex_tools::registry::ToolContext;

fn call(id: &str, name: &str, args: serde_json::Value) -> ToolCall {
    ToolCall {
        id: id.to_string(),
        name: name.to_string(),
        args,
    }
}

/// Turno com um `run_command` por comando pedido e uma resposta final.
fn turno(cfg: RexConfig, shell: Arc<dyn ShellRunner>, cmds: Vec<&str>) -> u32 {
    let script: Vec<LlmResponse> = cmds
        .iter()
        .enumerate()
        .map(|(i, c)| {
            ScriptedLlm::tool_turn(
                "",
                vec![call(
                    &format!("c{i}"),
                    "run_command",
                    serde_json::json!({"command": c, "timeout_ms": 10_000}),
                )],
            )
        })
        .chain(std::iter::once(ScriptedLlm::answer("fim")))
        .collect();

    let tools = ToolContext::new(cfg.clone(), Arc::new(NoNetworkFetcher), shell);
    let mut agent = Agent::new(cfg, Box::new(ScriptedLlm::new(script)), tools);
    let out = agent.run_turn("rode os comandos").expect("turno");
    assert_eq!(out.answer, "fim");
    // Comando tem efeito colateral: nenhum pode ser barrado pelo gate.
    assert_eq!(out.metrics.tool_blocked, 0, "metricas: {:?}", out.metrics);
    out.metrics.tool_calls
}

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex_pshell_{nome}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn dois_comandos_no_mesmo_turno_usam_um_so_interpretador() {
    let sh = Arc::new(PersistentShell::new());
    let cfg = RexConfig::new(workspace("spawn"));
    let built = turno(cfg, sh.clone(), vec!["echo um", "echo dois"]);
    assert_eq!(built, 2, "os dois comandos executaram");
    assert_eq!(
        sh.spawns(),
        1,
        "o interpretador tem de nascer uma vez e servir os dois comandos"
    );
}

#[test]
fn variavel_de_ambiente_sobrevive_de_um_comando_ao_outro() {
    let sh = Arc::new(PersistentShell::new());
    let cfg = RexConfig::new(workspace("env"));
    let (set_cmd, read_cmd) = if cfg!(target_os = "windows") {
        ("set REX_PERSIST=persistiu", "echo %REX_PERSIST%")
    } else {
        ("export REX_PERSIST=persistiu", "echo $REX_PERSIST")
    };
    let built = turno(cfg, sh.clone(), vec![set_cmd, read_cmd]);
    assert_eq!(built, 2);
    assert_eq!(sh.spawns(), 1, "mesmo processo nos dois comandos");
    // Contraprova direta no mesmo processo: se a sessao tivesse sido recriada, a
    // variavel nao existiria mais aqui.
    let cwd = std::env::current_dir().unwrap();
    let out = sh.run(read_cmd, &cwd, 10_000).unwrap();
    assert!(out.stdout.contains("persistiu"), "estado perdido: {out:?}");
}

#[test]
fn comando_que_falha_nao_derruba_a_sessao_do_turno() {
    let sh = Arc::new(PersistentShell::new());
    let cfg = RexConfig::new(workspace("falha"));
    let built = turno(
        cfg,
        sh.clone(),
        vec!["rex_comando_inexistente_xyz", "echo ainda vivo"],
    );
    assert_eq!(built, 2);
    assert_eq!(
        sh.spawns(),
        1,
        "o erro nao pode custar um interpretador novo"
    );
    let cwd = std::env::current_dir().unwrap();
    let out = sh.run("echo ainda vivo", &cwd, 10_000).unwrap();
    assert_eq!(out.status, 0, "{out:?}");
    assert!(out.stdout.contains("ainda vivo"), "{out:?}");
}

#[test]
fn cd_de_um_comando_nao_vaza_para_o_seguinte() {
    let dir = workspace("cwd");
    let sh = Arc::new(PersistentShell::new());
    let cfg = RexConfig::new(workspace("cwd_turno"));
    let (cd_cmd, read_cmd) = if cfg!(target_os = "windows") {
        (format!("cd /d \"{}\"", dir.display()), "cd".to_string())
    } else {
        (format!("cd '{}'", dir.display()), "pwd".to_string())
    };
    let built = turno(cfg, sh.clone(), vec![cd_cmd.as_str(), read_cmd.as_str()]);
    assert_eq!(built, 2);
    // O `run` do turno sempre reinjeta o cwd do comando: a sessao nao ficou presa no `dir`.
    assert_eq!(sh.spawns(), 1);
    let cwd = std::env::current_dir().unwrap();
    let out = sh.run(&read_cmd, &cwd, 10_000).unwrap();
    let needle = format!("rex_pshell_cwd_{}", std::process::id());
    assert!(
        !out.stdout.to_lowercase().contains(&needle),
        "o cd vazou para o comando seguinte: {out:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}
