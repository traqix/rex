//! Orçamento do turno: compactação do histórico, tetos e métricas de gasto.
//!
//! Regra calibrada (ADR-003):
//! ```text
//! trigger = tool_keep_full + compaction_slack   (8 + 8 = 16)
//! resultados vivos > trigger  ->  estiga os mais antigos até sobrar tool_keep_full
//! ```

pub mod compaction;
pub mod meter;

pub use compaction::{compact_history, live_tool_results};
pub use meter::{BudgetMeter, Limits, StopReason};
