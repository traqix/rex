//! Indice estrutural do projeto: simbolos, outline, busca lexica e o
//! `ContextPlanner` que monta o contexto antecipado (deterministico, sem LLM).

pub mod index;
pub mod planner;
pub mod symbols;

pub use index::{BuildStats, Index};
pub use planner::{ContextPlan, ContextPlanner};
pub use symbols::{extract_symbols, is_source_file, Lang, Symbol, SymbolKind};
