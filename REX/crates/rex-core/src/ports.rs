use std::path::Path;

use crate::error::RexResult;
use crate::message::{Message, ToolCall};

/// Esquema de uma ferramenta exposta ao modelo.
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct ToolSchema {
    pub name: String,
    pub description: String,
    /// JSON Schema dos parâmetros.
    pub parameters: serde_json::Value,
}

#[derive(Debug, Clone, Default)]
pub struct LlmRequest {
    pub messages: Vec<Message>,
    pub tools: Vec<ToolSchema>,
    pub max_output_tokens: Option<u32>,
    pub model: String,
}

#[derive(Debug, Clone, Default)]
pub struct Usage {
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
}

#[derive(Debug, Clone, Default)]
pub struct LlmResponse {
    pub content: String,
    pub tool_calls: Vec<ToolCall>,
    pub usage: Usage,
}

/// Porta do modelo. Implementação HTTP em `rex-llm`, dublê em teste: `ScriptedLlm`.
pub trait LlmClient {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse>;
}

#[derive(Debug, Clone, Default)]
pub struct ShellOutput {
    pub status: i32,
    pub stdout: String,
    pub stderr: String,
    pub timed_out: bool,
}

impl ShellOutput {
    pub fn combined(&self) -> String {
        let mut out = String::new();
        if !self.stdout.trim().is_empty() {
            out.push_str(self.stdout.trim_end());
        }
        if !self.stderr.trim().is_empty() {
            if !out.is_empty() {
                out.push('\n');
            }
            out.push_str(self.stderr.trim_end());
        }
        out
    }
}

/// Porta de execução de comando. Implementação em `rex-tools::shell`.
pub trait ShellRunner: Send + Sync {
    fn run(&self, command: &str, cwd: &Path, timeout_ms: u64) -> RexResult<ShellOutput>;
}

#[derive(Debug, Clone)]
pub struct FetchRequest {
    pub url: String,
    pub timeout_ms: u64,
    pub max_bytes: u64,
}

#[derive(Debug, Clone, Default)]
pub struct FetchResponse {
    pub status: u16,
    pub body: Vec<u8>,
    pub content_type: String,
    pub final_url: String,
    pub truncated: bool,
}

/// Porta de rede. Toda URL já chega **validada** por `rex-web::ssrf` (ADR-009).
pub trait Fetcher: Send + Sync {
    fn fetch(&self, req: &FetchRequest) -> RexResult<FetchResponse>;
}

/// Dublê: recusa qualquer requisição. Usado no `REX_WEB=off`.
pub struct NoNetworkFetcher;

impl Fetcher for NoNetworkFetcher {
    fn fetch(&self, req: &FetchRequest) -> RexResult<FetchResponse> {
        Err(crate::error::RexError::Tool(format!("rede desligada: {}", req.url)))
    }
}
