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
    /// Pede ao provedor que **cacheie o prefixo** (o `system` prompt) quando o
    /// dialeto suportar (`cache_control` no OpenRouter, ADR-052 / F8.9).
    ///
    /// O harness garante que `messages[0]` e' montado do mais estavel para o mais
    /// volatil (regras → memoria do projeto → resumo da sessao → antecipacao), de
    /// modo que o prefixo cacheado seja o maior possivel entre voltas e turnos.
    pub cache_system: bool,
}

#[derive(Debug, Clone, Default)]
pub struct Usage {
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    /// Tokens do prompt que o provedor serviu do **cache** (custo reduzido).
    /// `prompt_tokens_details.cached_tokens` no dialeto OpenAI/OpenRouter,
    /// `prompt_cache_hit_tokens` em provedores compativeis (ADR-044, F8.1).
    pub cached_tokens: u64,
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
        Err(crate::error::RexError::Tool(format!(
            "rede desligada: {}",
            req.url
        )))
    }
}

/// Quando uma ação precisa de aprovação humana (ADR-025).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ApprovalMode {
    /// Nunca pergunta (`REX_APPROVAL=off`).
    Off,
    /// Só comando destrutivo (`rm -rf`, `git reset --hard`, `del /s`, …).
    #[default]
    Destructive,
    /// Toda escrita/edição de arquivo e todo comando destrutivo.
    Always,
}

/// Pedido de aprovação que chega a quem decide (janela ou dublê de teste).
#[derive(Debug, Clone, Default, serde::Serialize, serde::Deserialize)]
pub struct ApprovalRequest {
    /// Identificador do pedido (`ap-1`, `ap-2`, …) para a casca responder.
    pub id: String,
    /// `command` | `write_file` | `edit_file`.
    pub kind: String,
    /// Uma linha legível: "comando destrutivo: git reset --hard …".
    pub summary: String,
    /// Comando inteiro ou diff unificado do que seria escrito.
    pub detail: String,
}

/// Resposta de quem decide.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ApprovalDecision {
    Allow,
    Deny,
}

/// Porta de aprovação. Implementação de produção: `rex-service::ApprovalDesk`
/// (bloqueia a thread do turno até a janela responder); dublê em teste: fixa.
pub trait Approver: Send + Sync {
    fn approve(&self, req: &ApprovalRequest) -> ApprovalDecision;
}
