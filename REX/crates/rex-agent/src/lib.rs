//! `rex-agent` - o loop do turno e a antecipacao deterministica (ADR-002, ADR-004).
//!
//! O chassi **nao espera** o modelo pedir o que o pedido ja nomeia: indice, outline,
//! busca lexical e paginas web citadas entram em `messages[0]` antes da primeira volta.

pub mod actionplan;
pub mod anticipate;
pub mod events;
pub mod prompt;
pub mod reread;
pub mod study;
pub mod turn;

pub use actionplan::{detect_intent, plan_action, ActionPlan, Intent};
pub use anticipate::{anticipate, Anticipation};
pub use events::TurnEvent;
pub use study::StudyTracker;
pub use turn::{Agent, Metrics, TurnOutcome};
