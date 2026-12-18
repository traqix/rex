//! Registro de ferramentas: despacho por nome, contexto de execucao e contrato de saida.
//!
//! `ToolOutput` e o unico canal de volta: conteudo em texto + grants de cobertura +
//! sinais de novidade/acao usados pelo orcamento (ADR-005, ADR-011).

use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use rex_core::{Fetcher, Grant, RexConfig, RexError, RexResult, ShellRunner};

use crate::specs::tool_specs;

/// O que uma ferramenta devolve ao loop do turno.
#[derive(Debug, Clone, Default)]
pub struct ToolOutput {
    /// Texto que entra no historico (`role: tool`).
    pub content: String,
    /// Faixas entregues nesta chamada (alimentam a cobertura do turno).
    pub grants: Vec<Grant>,
    /// A chamada trouxe informacao nova (zera estagnacao).
    pub novelty: bool,
    /// A chamada mudou o disco (zera maratona de leitura).
    pub action: bool,
    /// A chamada foi barrada pelo gate de leitura (nao gastou volta nem rede).
    pub blocked: bool,
    /// A acao foi negada (ou ficou sem aprovador) pelo gate de aprovacao (ADR-025).
    pub approval_denied: bool,
    /// O texto veio do cache do turno (mesma chamada, mesmo argumento).
    pub cached: bool,
    /// Diff unificado da escrita/edicao (ADR-025): vai para a janela e para o modelo.
    pub diff: Option<String>,
}

impl ToolOutput {
    pub fn text(content: impl Into<String>) -> Self {
        Self {
            content: content.into(),
            novelty: true,
            ..Default::default()
        }
    }

    pub fn blocked(msg: impl Into<String>) -> Self {
        Self {
            content: msg.into(),
            blocked: true,
            ..Default::default()
        }
    }

    pub fn failure(tool: &str, why: impl std::fmt::Display) -> Self {
        Self {
            content: format!("{tool} falhou: {why}"),
            ..Default::default()
        }
    }
}

/// Tudo o que uma ferramenta precisa do mundo (portas + config + workspace).
#[derive(Clone)]
pub struct ToolContext {
    pub cfg: RexConfig,
    pub fetcher: Arc<dyn Fetcher>,
    pub shell: Arc<dyn ShellRunner>,
    /// Gate de aprovacao humana (ADR-025). `Gate::off()` = nunca pergunta.
    pub gate: Arc<crate::gate::Gate>,
    /// Quem e o agente neste turno + o canal da equipe (ADR-027).
    /// `None` = agente sozinho: `send_message`/`read_messages` ficam de fora.
    pub member: Option<rex_core::Member>,
}

impl ToolContext {
    pub fn new(cfg: RexConfig, fetcher: Arc<dyn Fetcher>, shell: Arc<dyn ShellRunner>) -> Self {
        Self {
            cfg,
            fetcher,
            shell,
            gate: crate::gate::Gate::off(),
            member: None,
        }
    }

    /// Entra numa equipe: o agente ganha `send_message`/`read_messages` (ADR-027).
    pub fn with_member(mut self, member: rex_core::Member) -> Self {
        self.member = Some(member);
        self
    }

    /// Nome do agente neste turno (`None` = agente sozinho).
    pub fn member_name(&self) -> Option<&str> {
        self.member.as_ref().map(|m| m.name.as_str())
    }

    /// Liga o gate de aprovacao (a casca injeta o aprovador; CLI pode nao ter nenhum).
    pub fn with_gate(mut self, gate: Arc<crate::gate::Gate>) -> Self {
        self.gate = gate;
        self
    }

    pub fn root(&self) -> &Path {
        &self.cfg.workspace
    }
}

/// Converte um caminho relativo do modelo em caminho absoluto **dentro** do workspace.
/// Recusa `..`, absolutos e prefixos de disco (defesa contra escape do sandbox).
pub fn resolve_in_workspace(root: &Path, rel: &str) -> RexResult<PathBuf> {
    let raw = rel.trim();
    if raw.is_empty() || raw == "." {
        return Ok(root.to_path_buf());
    }
    let candidate = Path::new(raw);
    if candidate.is_absolute() {
        return Err(RexError::Tool(format!("caminho absoluto recusado: {rel}")));
    }
    for comp in candidate.components() {
        match comp {
            Component::ParentDir => return Err(RexError::Tool(format!("'..' recusado: {rel}"))),
            Component::Prefix(_) | Component::RootDir => {
                return Err(RexError::Tool(format!("caminho fora do workspace: {rel}")))
            }
            _ => {}
        }
    }
    Ok(root.join(candidate))
}

/// Caminho relativo (com `/`) de um arquivo dentro do workspace.
pub fn relative_path(root: &Path, abs: &Path) -> String {
    abs.strip_prefix(root)
        .unwrap_or(abs)
        .to_string_lossy()
        .replace('\\', "/")
}

/// Despacho. Nunca devolve `Err`: falha de ferramenta e texto no historico (ADR-011).
pub struct ToolRegistry;

impl ToolRegistry {
    pub fn specs() -> Vec<rex_core::ToolSchema> {
        tool_specs()
    }
}
