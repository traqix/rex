//! Gate de aprovacao humana (F7.12): a ponte entre a politica de risco e quem decide.
//!
//! O gate nao conhece janela: ele recebe um `Approver` (porta em `rex-core`). Na CLI
//! pode nao haver aprovador — nesse caso o comando destrutivo **nao roda** e o texto
//! explica como permitir (`REX_APPROVAL=off`). Seguro por padrao, explicito para mudar.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use rex_core::{ApprovalDecision, ApprovalMode, ApprovalRequest, Approver};

use crate::guard::{classify, Risk};

/// Decide se uma acao precisa de aprovacao e consulta o aprovador.
pub struct Gate {
    mode: ApprovalMode,
    approver: Option<Arc<dyn Approver>>,
    seq: AtomicU64,
}

impl Gate {
    pub fn new(mode: ApprovalMode, approver: Option<Arc<dyn Approver>>) -> Self {
        Self {
            mode,
            approver,
            seq: AtomicU64::new(0),
        }
    }

    /// Nenhuma aprovacao pedida (modo `off`, sem aprovador).
    pub fn off() -> Arc<Self> {
        Arc::new(Self::new(ApprovalMode::Off, None))
    }

    pub fn mode(&self) -> ApprovalMode {
        self.mode
    }

    pub fn has_approver(&self) -> bool {
        self.approver.is_some()
    }

    /// Comando: so pede aprovacao quando o risco justifica o modo configurado.
    pub fn check_command(&self, command: &str) -> Result<(), String> {
        if self.mode == ApprovalMode::Off {
            return Ok(());
        }
        let Risk::Destructive(motive) = classify(command) else {
            return Ok(());
        };
        self.ask(
            "command",
            format!("comando destrutivo: {motive}"),
            command.to_string(),
        )
    }

    /// Escrita/edicao: no modo `Always` toda mudanca de arquivo pede; nos outros nao.
    pub fn check_write(&self, kind: &str, path: &str, diff: &str) -> Result<(), String> {
        if self.mode != ApprovalMode::Always {
            return Ok(());
        }
        self.ask(kind, format!("{kind} em {path}"), diff.to_string())
    }

    fn ask(&self, kind: &str, summary: String, detail: String) -> Result<(), String> {
        let id = format!("ap-{}", self.seq.fetch_add(1, Ordering::SeqCst) + 1);
        let req = ApprovalRequest {
            id,
            kind: kind.to_string(),
            summary: summary.clone(),
            detail,
        };
        match &self.approver {
            Some(a) => match a.approve(&req) {
                ApprovalDecision::Allow => Ok(()),
                ApprovalDecision::Deny => Err(format!(
                    "APROVACAO NEGADA pelo usuario: {summary}\nA acao NAO foi executada. \
                     Proponha outra abordagem ou pergunte ao usuario."
                )),
            },
            None => Err(format!(
                "APROVACAO NECESSARIA e nenhum aprovador esta conectado: {summary}\n\
                 A acao NAO foi executada. Use REX_APPROVAL=off para permitir sem confirmacao."
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Fixa(ApprovalDecision);
    impl Approver for Fixa {
        fn approve(&self, _req: &ApprovalRequest) -> ApprovalDecision {
            self.0
        }
    }

    #[test]
    fn modo_off_nunca_pede() {
        let g = Gate::off();
        assert!(g.check_command("rm -rf build").is_ok());
        assert!(g.check_write("write_file", "a.rs", "diff").is_ok());
    }

    #[test]
    fn destructivo_sem_aprovador_nao_executa_e_explica() {
        let g = Gate::new(ApprovalMode::Destructive, None);
        let err = g.check_command("rm -rf build").unwrap_err();
        assert!(err.contains("APROVACAO NECESSARIA"), "{err}");
        assert!(err.contains("REX_APPROVAL=off"), "{err}");
        // Comando seguro passa mesmo sem aprovador.
        assert!(g.check_command("cargo test").is_ok());
        // Escrita nao pede no modo Destructive.
        assert!(g.check_write("write_file", "a.rs", "d").is_ok());
    }

    #[test]
    fn aprovador_nega_impede_a_acao() {
        let g = Gate::new(
            ApprovalMode::Destructive,
            Some(Arc::new(Fixa(ApprovalDecision::Deny))),
        );
        let err = g.check_command("git reset --hard").unwrap_err();
        assert!(err.contains("APROVACAO NEGADA"), "{err}");
        assert!(err.contains("NAO foi executada"), "{err}");
    }

    #[test]
    fn aprovador_permite_libera() {
        let g = Gate::new(
            ApprovalMode::Destructive,
            Some(Arc::new(Fixa(ApprovalDecision::Allow))),
        );
        assert!(g.check_command("git reset --hard").is_ok());
    }

    #[test]
    fn modo_always_pede_ate_escrita_inocente() {
        let g = Gate::new(
            ApprovalMode::Always,
            Some(Arc::new(Fixa(ApprovalDecision::Deny))),
        );
        let err = g
            .check_write("write_file", "notas.md", "@@ -1 +1 @@")
            .unwrap_err();
        assert!(err.contains("APROVACAO NEGADA"), "{err}");
    }
}
