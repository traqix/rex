use std::fmt;

/// Erro único do chassi. Regra: erro de ferramenta vira **texto** no histórico do LLM,
/// nunca `panic` (ADR-011).
pub enum RexError {
    Io(std::io::Error),
    Json(serde_json::Error),
    Config(String),
    Url(String),
    WebDisabled,
    Http { status: u16, message: String },
    Tool(String),
    Llm(String),
    Budget(String),
}

impl fmt::Display for RexError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            RexError::Io(e) => write!(f, "io: {e}"),
            RexError::Json(e) => write!(f, "json: {e}"),
            RexError::Config(m) => write!(f, "config: {m}"),
            RexError::Url(m) => write!(f, "url recusada: {m}"),
            RexError::WebDisabled => write!(f, "web desligado (REX_WEB=off)"),
            RexError::Http { status, message } => write!(f, "http {status}: {message}"),
            RexError::Tool(m) => write!(f, "ferramenta: {m}"),
            RexError::Llm(m) => write!(f, "llm: {m}"),
            RexError::Budget(m) => write!(f, "orcamento: {m}"),
        }
    }
}

impl fmt::Debug for RexError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{self}")
    }
}

impl std::error::Error for RexError {}

impl From<std::io::Error> for RexError {
    fn from(e: std::io::Error) -> Self {
        RexError::Io(e)
    }
}

impl From<serde_json::Error> for RexError {
    fn from(e: serde_json::Error) -> Self {
        RexError::Json(e)
    }
}

pub type RexResult<T> = Result<T, RexError>;
