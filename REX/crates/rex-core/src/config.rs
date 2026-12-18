use std::path::PathBuf;

use serde::{Deserialize, Serialize};

/// Configuração única do chassi. Todos os defaults foram calibrados pelas medições do
/// `mini_harness` (ver `DECISIONS.md`, ADR-003/004/006/009).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RexConfig {
    /// Raiz do projeto inspecionado.
    pub workspace: PathBuf,
    /// Resultados de ferramenta mantidos por inteiro após uma compactação.
    pub tool_keep_full: usize,
    /// Folga acima de `tool_keep_full` antes de compactar (trigger = keep_full + slack).
    pub compaction_slack: usize,
    /// Teto de caracteres que a janela de contexto pretende sustentar (freio de emergência).
    pub context_budget: usize,
    /// Teto **total** de voltas do turno (`None` = desligado).
    pub turn_ceiling: Option<u32>,
    /// Teto alternativo por número de chamadas ao modelo.
    pub max_turns: Option<u32>,
    /// Voltas consecutivas sem novidade que encerram o turno.
    pub stagnation_limit: u32,
    /// Voltas consecutivas sem ação (escrita/edição) que encerram o turno.
    pub read_marathon_limit: u32,
    /// Teto de caracteres por resultado de ferramenta.
    pub max_result_chars: usize,
    /// Orçamento do contexto antecipado (índice + busca).
    pub context_chars: usize,
    /// Máximo de símbolos no outline antecipado.
    pub outline_max_symbols: usize,
    /// Linhas pré-lidas de cada arquivo citado no pedido.
    pub prefetch_lines: u32,
    /// Acima disso a saída do shell vai para arquivo em vez do contexto.
    pub shell_output_threshold: usize,
    pub shell_head_lines: usize,
    pub shell_tail_lines: usize,
    /// Reaproveita um interpretador de longa vida entre comandos (ADR-017).
    /// `REX_PERSISTENT_SHELL=off` volta ao processo por comando (`StdShell`).
    pub persistent_shell: bool,
    /// Liga/desliga toda a capacidade web (`REX_WEB=off` desliga).
    pub web_enabled: bool,
    /// Orçamento do bloco web antecipado.
    pub web_plan_chars: usize,
    /// URLs antecipadas por turno (o resto fica para a ferramenta).
    pub web_max_plan_urls: usize,
    pub web_max_bytes: u64,
    pub web_timeout_ms: u64,
    pub web_default_chars: usize,
    /// Opt-in para hosts privados (intranet). Default: bloqueado (ADR-009).
    pub allow_private_hosts: bool,
    pub model: String,
    pub max_output_tokens: Option<u32>,
    /// Grava o historico de sessoes em `.rex/sessions/<id>.jsonl` (ADR-024).
    /// `REX_SESSIONS=off` desliga (auditoria e retomada).
    pub sessions_enabled: bool,
    /// Turnos anteriores que entram na retomada da sessao.
    pub session_resume_turns: usize,
    /// Orcamento de caracteres do bloco de retomada.
    pub session_resume_chars: usize,
    /// Orcamento do bloco de memoria do projeto (F8.8, ADR-051). Zero desliga.
    pub memory_chars: usize,
    /// Quando a acao pede aprovacao humana (ADR-025).
    /// `REX_APPROVAL=off|destructive|always`.
    pub approval: crate::ports::ApprovalMode,
}

impl Default for RexConfig {
    fn default() -> Self {
        Self {
            workspace: PathBuf::from("."),
            tool_keep_full: 8,
            compaction_slack: 8,
            context_budget: 600_000,
            turn_ceiling: Some(30),
            max_turns: None,
            stagnation_limit: 10,
            read_marathon_limit: 16,
            max_result_chars: 16_000,
            context_chars: 6_000,
            outline_max_symbols: 24,
            prefetch_lines: 200,
            shell_output_threshold: 2_000,
            shell_head_lines: 8,
            shell_tail_lines: 25,
            persistent_shell: true,
            web_enabled: true,
            web_plan_chars: 6_000,
            web_max_plan_urls: 2,
            web_max_bytes: 1_000_000,
            web_timeout_ms: 20_000,
            web_default_chars: 8_000,
            allow_private_hosts: false,
            model: "openrouter/auto".to_string(),
            max_output_tokens: None,
            sessions_enabled: true,
            session_resume_turns: 3,
            session_resume_chars: 1_200,
            memory_chars: 1_200,
            approval: crate::ports::ApprovalMode::Destructive,
        }
    }
}

impl RexConfig {
    pub fn new(workspace: impl Into<PathBuf>) -> Self {
        Self {
            workspace: workspace.into(),
            ..Self::default()
        }
    }

    /// Gatilho de compactação: acima disso o histórico perde os resultados mais antigos.
    pub fn compaction_trigger(&self) -> usize {
        self.tool_keep_full + self.compaction_slack
    }

    /// `turn_ceiling = 0` significa "sem teto".
    pub fn effective_turn_ceiling(&self) -> Option<u32> {
        self.turn_ceiling.filter(|v| *v > 0)
    }

    /// Aplica overrides de ambiente (`REX_*`). Nada obrigatório: tudo tem default.
    ///
    /// **Antes** de ler qualquer variável, carrega o `.env` (ver [`crate::dotenv`]):
    /// sem isso o `REX/.env` com `OPENROUTER_API_KEY`/`MODEL` era ignorado e o turno
    /// morria em "defina REX_API_KEY (ou OPENROUTER_API_KEY)".
    pub fn with_env(mut self) -> Self {
        crate::dotenv::load_for(&self.workspace);
        if let Some(v) = env_parse::<usize>("REX_TOOL_KEEP_FULL") {
            self.tool_keep_full = v;
        }
        if let Some(v) = env_parse::<usize>("REX_COMPACTION_SLACK") {
            self.compaction_slack = v;
        }
        if let Some(v) = env_parse::<u32>("REX_TURN_CEILING") {
            self.turn_ceiling = if v == 0 { None } else { Some(v) };
        }
        if let Some(v) = env_parse::<u32>("REX_MAX_TURNS") {
            self.max_turns = if v == 0 { None } else { Some(v) };
        }
        if let Some(v) = env_parse::<usize>("REX_CONTEXT_CHARS") {
            self.context_chars = v;
        }
        if let Some(v) = env_parse::<usize>("REX_WEB_PLAN_CHARS") {
            self.web_plan_chars = v;
        }
        if let Some(v) = env_parse::<usize>("REX_WEB_DEFAULT_CHARS") {
            self.web_default_chars = v;
        }
        if let Some(v) = env_parse::<u64>("REX_WEB_TIMEOUT_MS") {
            self.web_timeout_ms = v;
        }
        if let Some(v) = env_bool("REX_PERSISTENT_SHELL") {
            self.persistent_shell = v;
        }
        if let Some(v) = env_bool("REX_WEB") {
            self.web_enabled = v;
        }
        if let Some(v) = env_bool("REX_ALLOW_PRIVATE_HOSTS") {
            self.allow_private_hosts = v;
        }
        if let Some(v) = env_bool("REX_SESSIONS") {
            self.sessions_enabled = v;
        }
        if let Some(v) = env_parse::<usize>("REX_SESSION_TURNS") {
            self.session_resume_turns = v;
        }
        if let Some(v) = env_parse::<usize>("REX_MEMORY_CHARS") {
            self.memory_chars = v;
        }
        if let Some(v) = env_parse::<usize>("REX_SESSION_CHARS") {
            self.session_resume_chars = v;
        }
        if let Ok(v) = std::env::var("REX_APPROVAL") {
            self.approval = match v.trim().to_ascii_lowercase().as_str() {
                "off" | "0" | "no" => crate::ports::ApprovalMode::Off,
                "always" | "all" | "2" => crate::ports::ApprovalMode::Always,
                "destructive" | "1" | "on" => crate::ports::ApprovalMode::Destructive,
                _ => self.approval,
            };
        }
        // `REX_MODEL` manda; `MODEL` e aceito para reusar o `.env` do harness Python
        // (`MODEL=inclusionai/ling-3.0-flash`) sem renomear nada.
        if let Some(v) = crate::dotenv::env_first(&["REX_MODEL", "MODEL"]) {
            self.model = v;
        }
        if let Some(v) = crate::dotenv::env_first(&["REX_WORKSPACE"]) {
            self.workspace = PathBuf::from(v);
        }
        self
    }
}

fn env_parse<T: std::str::FromStr>(key: &str) -> Option<T> {
    std::env::var(key)
        .ok()
        .and_then(|v| v.trim().parse::<T>().ok())
}

fn env_bool(key: &str) -> Option<bool> {
    let raw = std::env::var(key).ok()?;
    match raw.trim().to_ascii_lowercase().as_str() {
        "1" | "on" | "true" | "yes" => Some(true),
        "0" | "off" | "false" | "no" => Some(false),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn trigger_de_compactacao_e_keep_mais_folga() {
        let cfg = RexConfig::default();
        assert_eq!(cfg.tool_keep_full, 8);
        assert_eq!(cfg.compaction_trigger(), 16);
    }

    #[test]
    fn teto_de_voltas_vem_ligado_e_zero_desliga() {
        let cfg = RexConfig::default();
        assert_eq!(cfg.effective_turn_ceiling(), Some(30));
        let off = RexConfig {
            turn_ceiling: Some(0),
            ..Default::default()
        };
        assert_eq!(off.effective_turn_ceiling(), None);
    }

    #[test]
    fn web_e_privados_bloqueados_por_padrao() {
        let cfg = RexConfig::default();
        assert!(cfg.web_enabled);
        assert!(!cfg.allow_private_hosts);
    }
}
