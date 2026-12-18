//! Eventos de progresso do turno.
//!
//! Sao o unico canal entre o loop e a casca grafica: o `Agent` emite, a casca
//! consuma. Nao carregam `RexError` nem ponteiros - so dados serializaveis, para
//! atravessarem a fronteira do Tauri como JSON.

/// Um passo observavel do turno.
#[derive(Debug, Clone, serde::Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum TurnEvent {
    /// A antecipacao deterministica terminou (sem gasto de volta).
    Anticipated {
        chars: usize,
        files: usize,
        web: usize,
        /// Passos de acao ja prontos (write/edit + verificacao).
        actions: usize,
        /// Arquivo-alvo resolvido pelo plano de acao (`None` = nenhum).
        target: Option<String>,
    },
    /// Comecou uma volta: a chamada ao modelo esta para sair.
    RoundStarted { round: u32 },
    /// A compactacao estigou resultados antigos (ADR-021: o stub leva linhas-ancora).
    Compacted { dropped: usize, anchors: usize },
    /// Uma tool call vai ser despachada.
    ToolCalled { round: u32, name: String, args_chars: usize },
    /// Uma tool call terminou.
    ToolDone {
        round: u32,
        name: String,
        blocked: bool,
        novelty: bool,
        action: bool,
        chars: usize,
    },
    /// O turno vai encerrar por teto/cancelamento.
    Stopped { reason: String },
    /// Uma acao destrutiva espera resposta humana (ADR-025): o turno fica bloqueado
    /// ate a casca responder (`respond_approval`). `detail` e o diff ou o comando.
    ApprovalRequested { id: String, what: String, summary: String, detail: String },
}
