//! Indice estrutural do projeto: simbolos, outline, busca lexica e o
//! `ContextPlanner` que monta o contexto antecipado (deterministico, sem LLM).
//!
//! `IndexHandle` (ADR-018) mantem o indice **vivo**: entre turnos, so o que mudou
//! (`mtime` + tamanho) e re-parseado, e o resultado fica em `.rex/index.json`.

pub mod ast;
pub mod cache;
pub mod gojava;
pub mod handle;
pub mod jsast;
pub mod index;
pub mod planner;
pub mod pyast;
pub mod refs;
pub mod structure;
pub mod symbols;
pub mod watch;

pub use cache::{CachedFile, IndexCache};
pub use handle::IndexHandle;
pub use watch::{Engine, IndexWatcher};
pub use index::{BuildStats, Delta, Index};
pub use planner::{ContextPlan, ContextPlanner};
pub use refs::{extract_refs, FileRef, Impact, ImpactFile, RefGraph, Site};
pub use ast::RustAst;
pub use gojava::GoJavaAst;
pub use jsast::JsAst;
pub use symbols::{extract_symbols, is_source_file, Lang, Symbol, SymbolExtractor, SymbolKind};

