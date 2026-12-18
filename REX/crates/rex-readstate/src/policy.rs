use rex_core::message::Grant;
use rex_core::text::truncate_chars;

use crate::coverage::{Coverage, Gate};

/// Prefixo estavel que o modelo reconhece (o prompt de sistema ensina a respeitar).
pub const BLOCKED_PREFIX: &str = "LEITURA BLOQUEADA:";

/// Um grant pronto para ser registrado quando a entrega e anexada ao contexto.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GrantRecord {
    pub key: String,
    pub from: u32,
    pub to: u32,
    pub total: u32,
}

impl GrantRecord {
    pub fn new(key: impl Into<String>, from: u32, to: u32, total: u32) -> Self {
        Self {
            key: key.into(),
            from,
            to,
            total,
        }
    }

    pub fn into_grant(self) -> Grant {
        Grant {
            key: self.key,
            from: self.from,
            to: self.to,
            total: self.total,
        }
    }
}

pub fn gate_message(gate: &Gate) -> Option<String> {
    match gate {
        Gate::Allow => None,
        Gate::Blocked(why) => Some(format!("{BLOCKED_PREFIX} {why}")),
    }
}

/// Normaliza o que veio na chamada para o gate: `read_file` pede `offset/limit`.
/// `offset` ausente = 1; `limit` ausente = total (arquivo inteiro).
pub fn read_coverage(
    cov: &Coverage,
    key: &str,
    offset: Option<u32>,
    limit: Option<u32>,
    total: u32,
) -> Gate {
    let from = offset.unwrap_or(1).max(1);
    let to = match limit {
        Some(l) => from
            .saturating_add(l.saturating_sub(1))
            .min(total.max(from)),
        None if total > 0 => total,
        None => from,
    };
    crate::coverage::gate_read(cov, key, from, to, total)
}

/// Resumo textual da cobertura (para o prompt de sistema / diagnostico).
pub fn describe(cov: &Coverage, max_chars: usize) -> String {
    if cov.keys().next().is_none() {
        return String::new();
    }
    let mut out = String::from("COBERTURA (ja entregue ao contexto):\n");
    for key in cov.keys() {
        let entry = cov.entry(key).unwrap();
        let faixas: Vec<String> = entry
            .ranges
            .ranges()
            .iter()
            .map(|(f, t)| format!("{f}-{t}"))
            .collect();
        out.push_str(&format!(
            "- {key}: {}/{} linhas [{}]\n",
            entry.ranges.covered_lines(),
            entry.total,
            faixas.join(", ")
        ));
    }
    truncate_chars(&out, max_chars).to_string()
}
