//! Cliente HTTP OpenAI-compativel (`/chat/completions`), com retentativa em 429.
//!
//! Nao requer `ureq` para existir: sem a feature `http`, `complete` devolve erro claro.

use rex_core::{LlmClient, LlmRequest, LlmResponse, RexError, RexResult, ToolCall, Usage};

pub const DEFAULT_BASE_URL: &str = "https://openrouter.ai/api/v1";

#[derive(Debug, Clone)]
pub struct OpenRouterClient {
    pub base_url: String,
    pub api_key: String,
    pub model: String,
    pub retries: u32,
    pub retry_wait_ms: u64,
}

impl OpenRouterClient {
    pub fn from_env() -> Self {
        // O `.env` pode nao ter sido carregado ainda (o cliente tambem e criado em
        // teste/CLI isolado). `load_for` e idempotente: chamar de novo e barato, e
        // ele ja procura no diretorio atual e na pasta do executavel.
        rex_core::dotenv::load_for(std::path::Path::new("."));

        let base_url = rex_core::dotenv::env_first(&["REX_BASE_URL", "OPENROUTER_BASE_URL"])
            .unwrap_or_else(|| DEFAULT_BASE_URL.to_string());
        let api_key =
            rex_core::dotenv::env_first(&["REX_API_KEY", "OPENROUTER_API_KEY"]).unwrap_or_default();
        let model = rex_core::dotenv::env_first(&["REX_MODEL", "MODEL"])
            .unwrap_or_else(|| "openrouter/auto".to_string());
        let retries = std::env::var("REX_RATE_LIMIT_RETRIES")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(2);
        let retry_wait_ms = std::env::var("REX_RATE_LIMIT_WAIT_MS")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(2_000);
        Self {
            base_url,
            api_key,
            model,
            retries,
            retry_wait_ms,
        }
    }

    pub fn endpoint(&self) -> String {
        format!("{}/chat/completions", self.base_url.trim_end_matches('/'))
    }

    /// Corpo da requisicao no dialeto OpenAI (tools + messages).
    pub fn payload(&self, req: &LlmRequest) -> serde_json::Value {
        let messages: Vec<serde_json::Value> = req
            .messages
            .iter()
            .map(|m| {
                let role = match m.role {
                    rex_core::Role::System => "system",
                    rex_core::Role::User => "user",
                    rex_core::Role::Assistant => "assistant",
                    rex_core::Role::Tool => "tool",
                };
                let mut v = serde_json::json!({"role": role, "content": m.content});
                if !m.tool_calls.is_empty() {
                    let calls: Vec<serde_json::Value> = m
                        .tool_calls
                        .iter()
                        .map(|c| {
                            serde_json::json!({
                                "id": c.id,
                                "type": "function",
                                "function": {
                                    "name": c.name,
                                    "arguments": c.args.to_string()
                                }
                            })
                        })
                        .collect();
                    v["tool_calls"] = serde_json::Value::Array(calls);
                }
                if let Some(id) = &m.tool_call_id {
                    v["tool_call_id"] = serde_json::Value::String(id.clone());
                }
                v
            })
            .collect();
        let tools: Vec<serde_json::Value> = req
            .tools
            .iter()
            .map(|t| {
                serde_json::json!({
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters
                    }
                })
            })
            .collect();
        let mut body = serde_json::json!({
            "model": if req.model.is_empty() { &self.model } else { &req.model },
            "messages": messages
        });
        if !tools.is_empty() {
            body["tools"] = serde_json::Value::Array(tools);
        }
        if let Some(max) = req.max_output_tokens {
            body["max_tokens"] = serde_json::json!(max);
        }
        body
    }

    /// Interpreta a resposta do provedor (content + tool_calls + usage).
    pub fn parse_response(value: &serde_json::Value) -> RexResult<LlmResponse> {
        let choice = value
            .get("choices")
            .and_then(|c| c.get(0))
            .ok_or_else(|| RexError::Llm("resposta sem choices".into()))?;
        let message = choice
            .get("message")
            .cloned()
            .unwrap_or(serde_json::Value::Null);
        let content = message
            .get("content")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let mut tool_calls = Vec::new();
        for (i, call) in message
            .get("tool_calls")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default()
            .iter()
            .enumerate()
        {
            let id = call
                .get("id")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let func = call
                .get("function")
                .cloned()
                .unwrap_or(serde_json::Value::Null);
            let name = func
                .get("name")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let args = func
                .get("arguments")
                .and_then(|v| v.as_str())
                .and_then(|s| serde_json::from_str::<serde_json::Value>(s).ok())
                .unwrap_or(serde_json::Value::Null);
            tool_calls.push(ToolCall {
                id: if id.is_empty() {
                    format!("call_{i}")
                } else {
                    id
                },
                name,
                args,
            });
        }
        let usage = value
            .get("usage")
            .cloned()
            .unwrap_or(serde_json::Value::Null);
        Ok(LlmResponse {
            content,
            tool_calls,
            usage: Usage {
                prompt_tokens: usage
                    .get("prompt_tokens")
                    .and_then(|v| v.as_u64())
                    .unwrap_or(0),
                completion_tokens: usage
                    .get("completion_tokens")
                    .and_then(|v| v.as_u64())
                    .unwrap_or(0),
            },
        })
    }
}

impl LlmClient for OpenRouterClient {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        if self.api_key.trim().is_empty() {
            return Err(RexError::Llm(
                "defina REX_API_KEY (ou OPENROUTER_API_KEY) para chamar o modelo".into(),
            ));
        }
        #[cfg(feature = "http")]
        {
            let body = self.payload(req);
            let url = self.endpoint();
            let mut attempt = 0u32;
            loop {
                let resp = ureq::post(&url)
                    .set("Authorization", &format!("Bearer {}", self.api_key))
                    .set("Content-Type", "application/json")
                    .timeout(std::time::Duration::from_secs(120))
                    .send_string(&body.to_string());
                match resp {
                    Ok(r) => {
                        let raw = r.into_string()?;
                        let v: serde_json::Value = serde_json::from_str(&raw)
                            .map_err(|e| RexError::Llm(format!("resposta invalida: {e}")))?;
                        return Self::parse_response(&v);
                    }
                    Err(ureq::Error::Status(429, _)) if attempt < self.retries => {
                        attempt += 1;
                        std::thread::sleep(std::time::Duration::from_millis(self.retry_wait_ms));
                    }
                    Err(ureq::Error::Status(code, r)) => {
                        let text = r.into_string().unwrap_or_default();
                        return Err(RexError::Http {
                            status: code,
                            message: text,
                        });
                    }
                    Err(e) => return Err(RexError::Llm(e.to_string())),
                }
            }
        }
        #[cfg(not(feature = "http"))]
        {
            let _ = req;
            Err(RexError::Llm(
                "reexecute com a feature `http` para chamar o provedor".into(),
            ))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rex_core::{Message, ToolSchema};

    fn client() -> OpenRouterClient {
        OpenRouterClient {
            base_url: DEFAULT_BASE_URL.into(),
            api_key: "k".into(),
            model: "m".into(),
            retries: 0,
            retry_wait_ms: 1,
        }
    }

    #[test]
    fn payload_leva_tools_e_tool_results() {
        let mut req = LlmRequest {
            model: "m".into(),
            ..Default::default()
        };
        req.messages.push(Message::system("sys"));
        req.messages.push(Message::tool("c1", "resultado"));
        req.tools.push(ToolSchema {
            name: "read_file".into(),
            description: "le".into(),
            parameters: serde_json::json!({"type": "object"}),
        });
        let v = client().payload(&req);
        assert_eq!(v["messages"][1]["role"], "tool");
        assert_eq!(v["messages"][1]["tool_call_id"], "c1");
        assert_eq!(v["tools"][0]["function"]["name"], "read_file");
    }

    #[test]
    fn parse_le_content_tool_calls_e_usage() {
        let v = serde_json::json!({
            "choices": [{"message": {
                "content": "pensando",
                "tool_calls": [{"id": "a1", "function": {"name": "read_file", "arguments": "{\"path\":\"x.rs\"}"}}]
            }}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}
        });
        let r = OpenRouterClient::parse_response(&v).unwrap();
        assert_eq!(r.content, "pensando");
        assert_eq!(r.tool_calls[0].name, "read_file");
        assert_eq!(r.tool_calls[0].args["path"], "x.rs");
        assert_eq!(r.usage.prompt_tokens, 10);
    }

    #[test]
    fn sem_api_key_erro_claro() {
        let c = OpenRouterClient {
            api_key: String::new(),
            ..client()
        };
        let err = c.complete(&LlmRequest::default()).unwrap_err().to_string();
        assert!(err.contains("REX_API_KEY"), "{err}");
    }
}
