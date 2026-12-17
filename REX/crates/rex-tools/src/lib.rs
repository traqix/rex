//! `rex-tools` - as ferramentas que o LLM pode pedir, o registro que as despacha e o
//! *spill* de saida grande para disco (ADR-006, ADR-011).
//!
//! Regra de ouro: erro de ferramenta vira **texto** no historico, nunca `panic`.

pub mod batch;
pub mod cache;
pub mod registry;
pub mod shell;
pub mod specs;
pub mod spill;
pub mod tools;

pub use registry::{ToolContext, ToolOutput, ToolRegistry};
pub use shell::{FakeShell, StdShell};
pub use specs::{tool_names, tool_specs};
