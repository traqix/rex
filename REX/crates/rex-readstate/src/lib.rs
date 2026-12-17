//! Cobertura de leitura: quais faixas de quais documentos o modelo **ja viu**.
//!
//! A cobertura nunca e estado mutavel solto: e reconstruida dos *grants* vivos
//! (ADR-005), de modo que compactar um resultado devolve a faixa ao estado "nao lida".

pub mod coverage;
pub mod keys;
pub mod policy;

pub use coverage::{gate_read, Coverage, Gate, RangeSet};
pub use keys::{file_key, normalize_url, web_key};
pub use policy::{describe, gate_message, read_coverage, GrantRecord, BLOCKED_PREFIX};
