//! `rex-core` - tipos, configuracao, erros, chaves e **portas** (traits) do chassi REX.
//!
//! Nada aqui conhece HTTP, processo ou modelo: so contratos e dados.

pub mod bus;
pub mod config;
pub mod dotenv;
pub mod error;
pub mod keys;
pub mod message;
pub mod ports;
pub mod structure;
pub mod text;

pub use bus::{Bus, BusMessage, Channel, ChannelError, Member, MessageKind, ALL};
pub use config::RexConfig;
pub use dotenv::{env_first, load_for as load_dotenv};
pub use error::{RexError, RexResult};
pub use message::{Grant, Message, Role, ToolCall};
pub use structure::{QueryAnswer, QueryKey, StructSym};
pub use ports::{
    ApprovalDecision, ApprovalMode, ApprovalRequest, Approver, FetchRequest, FetchResponse,
    Fetcher, LlmClient, LlmRequest, LlmResponse, NoNetworkFetcher, ShellOutput, ShellRunner,
    ToolSchema, Usage,
};
