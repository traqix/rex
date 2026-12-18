//! Fetcher HTTP (feature `http`): `ureq` + teto de bytes + timeout.
//!
//! Toda URL chega aqui ja validada por `ssrf::validate_url` — e a validacao e refeita
//! por defesa em profundidade (ADR-009).

use std::io::Read;
use std::time::Duration;

use rex_core::{FetchRequest, FetchResponse, Fetcher, RexError, RexResult};

use crate::ssrf::validate_url;

pub struct HttpFetcher {
    user_agent: String,
}

impl Default for HttpFetcher {
    fn default() -> Self {
        Self::new()
    }
}

impl HttpFetcher {
    pub fn new() -> Self {
        Self {
            user_agent: "rex-chassi/0.1".to_string(),
        }
    }

    pub fn with_user_agent(ua: impl Into<String>) -> Self {
        Self {
            user_agent: ua.into(),
        }
    }
}

impl Fetcher for HttpFetcher {
    fn fetch(&self, req: &FetchRequest) -> RexResult<FetchResponse> {
        let url = validate_url(&req.url, false)?;
        let timeout = Duration::from_millis(req.timeout_ms.max(1));
        let agent = ureq::AgentBuilder::new()
            .timeout(timeout)
            .user_agent(&self.user_agent)
            .build();

        let response = match agent.get(&url).call() {
            Ok(r) => r,
            Err(ureq::Error::Status(code, resp)) => {
                return Err(RexError::Http {
                    status: code,
                    message: resp.status_text().to_string(),
                })
            }
            Err(e) => {
                return Err(RexError::Http {
                    status: 0,
                    message: e.to_string(),
                })
            }
        };

        let status = response.status();
        let content_type = response.content_type().to_string();
        let final_url = response.get_url().to_string();
        let limit = req.max_bytes.max(1) as usize;

        let mut body: Vec<u8> = Vec::new();
        let mut reader = response.into_reader().take(limit as u64);
        reader.read_to_end(&mut body).map_err(|e| RexError::Http {
            status,
            message: format!("leitura do corpo: {e}"),
        })?;

        let truncated = body.len() >= limit;
        Ok(FetchResponse {
            status,
            body,
            content_type,
            final_url,
            truncated,
        })
    }
}
