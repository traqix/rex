//! `rex-tools` - as ferramentas que o LLM pode pedir, o registro que as despacha e o
//! *spill* de saida grande para disco (ADR-006, ADR-011).
//!
//! Regra de ouro: erro de ferramenta vira **texto** no historico, nunca `panic`.

pub mod batch;
pub mod bus;
pub mod cache;
pub mod diff;
pub mod gate;
pub mod guard;
pub mod pshell;
pub mod registry;
pub mod shell;
pub mod specs;
pub mod spill;
pub mod tools;

pub use gate::Gate;
pub use guard::{classify, Risk};
pub use registry::{ToolContext, ToolOutput, ToolRegistry};
pub use shell::{FakeShell, StdShell};
pub use specs::{bus_specs, tool_names, tool_specs, tool_specs_for};

use std::sync::Arc;

use rex_core::{RexConfig, ShellRunner};

/// Runner de producao conforme a config: interpretador persistente (ADR-017) ou um
/// processo por comando (`StdShell`). E o unico ponto que decide, CLI e casca usam este.
pub fn default_shell(cfg: &RexConfig) -> Arc<dyn ShellRunner> {
    if cfg.persistent_shell {
        Arc::new(pshell::PersistentShell::new())
    } else {
        Arc::new(StdShell)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_shell_roda_comando_de_verdade() {
        let cfg = RexConfig::default();
        assert!(cfg.persistent_shell, "persistente vem ligado");
        let shell = default_shell(&cfg);
        let cwd = std::env::current_dir().unwrap();
        let out = shell.run("echo rex_chassi", &cwd, 10_000).unwrap();
        assert_eq!(out.status, 0, "{out:?}");
        assert!(out.stdout.contains("rex_chassi"), "{out:?}");
    }

    #[test]
    fn desligar_na_config_usa_shell_por_processo() {
        let cfg = RexConfig {
            persistent_shell: false,
            ..RexConfig::default()
        };
        let shell = default_shell(&cfg);
        let cwd = std::env::current_dir().unwrap();
        let out = shell.run("echo rex_chassi", &cwd, 10_000).unwrap();
        assert_eq!(out.status, 0, "{out:?}");
    }
}
