//! `rex-service` - a camada que a casca grafica (Tauri, CLI) chama.
//!
//! Nao conhece janela nem HTTP: recebe um `RexConfig`, fabrica o agente de cada turno,
//! transmite o stream de `TurnEvent` e expoe o cancelamento. Todo o resto do chassi
//! continua igual - este crate e so o ponto de entrada "de fora".

pub mod approval;
pub mod doctor;
pub mod service;
pub mod team;

pub use approval::{ApprovalDesk, APPROVAL_TIMEOUT};
pub use doctor::{diagnose, diagnose_service, diagnose_with, Check, Doctor, Level};
pub use rex_session::{SessionInfo, ToolStep, Transcript, Turn};
pub use service::{IndexStatus, LlmSource, TurnReport, TurnService};
pub use team::{AgentAnswer, RoleInfo, TeamReport};
