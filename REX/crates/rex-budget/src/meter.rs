use rex_core::{RexConfig, RexError, RexResult};

/// Por que o turno parou.
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub enum StopReason {
    /// O modelo respondeu sem pedir ferramenta.
    Completed,
    /// Teto **total** de voltas (`turn_ceiling`).
    TurnCeiling,
    /// Teto alternativo por contagem de voltas (`max_turns`).
    MaxTurns,
    /// `stagnation_limit` voltas seguidas sem novidade.
    Stagnation,
    /// `read_marathon_limit` voltas seguidas sem acao.
    ReadMarathon,
    /// Erro fatal do modelo (nao de ferramenta).
    LlmError,
    /// Cancelado pela casca (botao parar).
    Cancelled,
}

impl StopReason {
    /// Texto estavel (o mesmo do `serde`, snake_case) — vai para o `.jsonl` da sessao.
    pub fn as_str(&self) -> &'static str {
        match self {
            StopReason::Completed => "completed",
            StopReason::TurnCeiling => "turn_ceiling",
            StopReason::MaxTurns => "max_turns",
            StopReason::Stagnation => "stagnation",
            StopReason::ReadMarathon => "read_marathon",
            StopReason::LlmError => "llm_error",
            StopReason::Cancelled => "cancelled",
        }
    }

    pub fn message(&self) -> &'static str {
        match self {
            StopReason::Completed => "turno concluido pelo modelo",
            StopReason::TurnCeiling => "teto de voltas do turno atingido (REX_TURN_CEILING)",
            StopReason::MaxTurns => "limite de voltas configurado (max_turns) atingido",
            StopReason::Stagnation => "voltas seguidas sem novidade - turno encerrado",
            StopReason::ReadMarathon => "maratona de leituras sem acao - turno encerrado",
            StopReason::LlmError => "erro do modelo",
            StopReason::Cancelled => "turno cancelado pelo usuario",
        }
    }
}

/// Limites efetivos derivados da configuracao.
#[derive(Debug, Clone, Copy)]
pub struct Limits {
    pub turn_ceiling: Option<u32>,
    pub max_turns: Option<u32>,
    pub stagnation_limit: u32,
    pub read_marathon_limit: u32,
}

impl Limits {
    pub fn from_config(cfg: &RexConfig) -> Self {
        Self {
            turn_ceiling: cfg.effective_turn_ceiling(),
            max_turns: cfg.max_turns,
            stagnation_limit: cfg.stagnation_limit,
            read_marathon_limit: cfg.read_marathon_limit,
        }
    }
}

/// Contador de gasto do turno. `next_round` e chamado **uma vez por volta**, antes da
/// chamada ao modelo, e devolve o motivo de parada se algum teto foi cruzado.
#[derive(Debug, Clone, Default)]
pub struct BudgetMeter {
    pub rounds: u32,
    pub model_calls: u32,
    pub stagnation: u32,
    pub marathon: u32,
    pub compacted_results: u32,
    /// Linhas-ancora preservadas nos stubs (ADR-021).
    pub compacted_anchors: u32,
    /// Linhas-ancora estruturais (simbolos do indice, ADR-036).
    pub compacted_structural: u32,
    /// Chamadas com argumentos volumosos trocados por marcador (ADR-045).
    pub compacted_args: u32,
    /// Chars de argumento que deixaram de ser reenviados a cada volta (ADR-045).
    pub compacted_args_chars: u64,
    /// Resultados poupados por pin do arquivo em estudo (F8.4, ADR-047).
    pub pinned_results: u32,
    /// Chars liberados porque o teto `context_budget` estourou (F8.5, ADR-048).
    pub budget_freed_chars: u64,
    /// Pico de chars do prompt de fato enviado ao modelo (F8.5, ADR-048).
    ///
    /// E' a medida que faltava para responder "a compactacao esta funcionando?":
    /// `compacted_results` diz quantas coisas sairam, nao **quao grande** ficou a
    /// janela. Sem o pico nao havia como ver o orcamento estourar e voltar.
    pub context_chars_peak: usize,
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    /// Tokens do prompt servidos do cache do provedor (ADR-044, F8.1).
    pub cached_tokens: u64,
}

impl BudgetMeter {
    pub fn new() -> Self {
        Self::default()
    }

    /// Registra o resultado da volta anterior e decide se o turno continua.
    ///
    /// Devolve o motivo de parada (`Some`) em vez de erro: o loop do turno precisa
    /// distinguir teto de falha, para reportar `StopReason` nas metricas.
    pub fn step(
        &mut self,
        limits: &Limits,
        had_novelty: bool,
        had_action: bool,
    ) -> Option<StopReason> {
        self.rounds += 1;
        if let Some(ceiling) = limits.turn_ceiling {
            if self.rounds > ceiling {
                return Some(StopReason::TurnCeiling);
            }
        }
        if let Some(max) = limits.max_turns {
            if self.rounds > max {
                return Some(StopReason::MaxTurns);
            }
        }
        if had_novelty {
            self.stagnation = 0;
        } else {
            self.stagnation += 1;
            if self.stagnation > limits.stagnation_limit {
                return Some(StopReason::Stagnation);
            }
        }
        if had_action {
            self.marathon = 0;
        } else {
            self.marathon += 1;
            if self.marathon > limits.read_marathon_limit {
                return Some(StopReason::ReadMarathon);
            }
        }
        None
    }

    /// Mesma decisao de `step`, porem como `Err` (API historica).
    pub fn next_round(
        &mut self,
        limits: &Limits,
        had_novelty: bool,
        had_action: bool,
    ) -> RexResult<()> {
        match self.step(limits, had_novelty, had_action) {
            Some(reason) => Err(RexError::Budget(reason.message().to_string())),
            None => Ok(()),
        }
    }

    pub fn count_model_call(
        &mut self,
        prompt_tokens: u64,
        completion_tokens: u64,
        cached_tokens: u64,
    ) {
        self.model_calls += 1;
        self.prompt_tokens += prompt_tokens;
        self.completion_tokens += completion_tokens;
        // O provedor nunca devolve mais tokens cacheados do que o prompt inteiro.
        self.cached_tokens += cached_tokens.min(prompt_tokens);
    }

    pub fn count_compaction(&mut self, n: usize, anchors: usize, structural: usize) {
        self.compacted_results += n as u32;
        self.compacted_anchors += anchors as u32;
        self.compacted_structural += structural as u32;
    }

    /// Argumentos volumosos trocados por marcador (F8.3, ADR-045).
    pub fn count_arg_stubs(&mut self, calls: usize, chars: usize) {
        self.compacted_args += calls as u32;
        self.compacted_args_chars += chars as u64;
    }

    /// Registra o tamanho do prompt de uma volta, guardando o **pico** (F8.5).
    pub fn count_context_chars(&mut self, chars: usize) {
        if chars > self.context_chars_peak {
            self.context_chars_peak = chars;
        }
    }

    /// Resultados poupados por pin (F8.4) e chars liberados pelo teto (F8.5).
    pub fn count_pins_and_budget(&mut self, pinned: usize, freed: usize) {
        self.pinned_results += pinned as u32;
        self.budget_freed_chars += freed as u64;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn limits() -> Limits {
        Limits::from_config(&RexConfig::default())
    }

    #[test]
    fn teto_total_dispara_na_volta_31() {
        let mut m = BudgetMeter::new();
        for _ in 0..30 {
            m.next_round(&limits(), true, true).unwrap();
        }
        let err = m.next_round(&limits(), true, true).unwrap_err().to_string();
        assert!(err.contains("teto de voltas"), "{err}");
    }

    #[test]
    fn estagnacao_dispara_apos_10_voltas_sem_novidade() {
        let mut m = BudgetMeter::new();
        for _ in 0..10 {
            m.next_round(&limits(), false, true).unwrap();
        }
        let err = m
            .next_round(&limits(), false, true)
            .unwrap_err()
            .to_string();
        assert!(err.contains("sem novidade"), "{err}");
    }

    #[test]
    fn uma_escrita_zera_a_maratona() {
        // Sem teto total: o que se mede aqui e so a maratona (15+1+16 = 32 voltas
        // cruzaria `turn_ceiling = 30` do default e mascararia o motivo real).
        let l = Limits {
            turn_ceiling: None,
            ..limits()
        };
        let mut m = BudgetMeter::new();
        for _ in 0..15 {
            m.next_round(&l, true, false).unwrap();
        }
        m.next_round(&l, true, true).unwrap();
        assert_eq!(m.marathon, 0);
        for _ in 0..16 {
            m.next_round(&l, true, false).unwrap();
        }
        let err = m.next_round(&l, true, false).unwrap_err().to_string();
        assert!(err.contains("maratona"), "{err}");
    }

    #[test]
    fn tokens_cacheados_somam_e_nunca_passam_do_prompt() {
        // ADR-044 (F8.1): o provedor pode devolver cache > prompt em provedor
        // quebrado; o medidor clampa para a taxa de acerto nunca passar de 100%.
        let mut m = BudgetMeter::new();
        m.count_model_call(1000, 10, 640);
        m.count_model_call(500, 10, 9_999);
        assert_eq!(m.prompt_tokens, 1500);
        assert_eq!(m.completion_tokens, 20);
        assert_eq!(m.cached_tokens, 640 + 500);
        assert!(m.cached_tokens <= m.prompt_tokens);
    }
}
