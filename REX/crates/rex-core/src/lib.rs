//! `rex-core` - tipos, configuracao, erros, chaves e **portas** (traits) do chassi REX.
//!
//! Nada aqui conhece HTTP, processo ou modelo: so contratos e dados.

pub mod config;
pub mod error;
pub mod keys;
pub mod message;
pub mod ports;
pub mod text;

pub use config::RexConfig;
pub use error::{RexError, RexResult};
pub use message::{Grant, Message, Role, ToolCall};
pub use ports::{
    ApprovalDecision, ApprovalMode, ApprovalRequest, Approver, FetchRequest, FetchResponse,
    Fetcher, LlmClient, LlmRequest, LlmResponse, NoNetworkFetcher, ShellOutput, ShellRunner,
    ToolSchema, Usage,
};
