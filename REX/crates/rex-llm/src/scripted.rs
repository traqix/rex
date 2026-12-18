//! Dublê de modelo para testes e `selftest`: devolve respostas roteirizadas em ordem.
//!
//! Cada `LlmResponse` e consumida uma vez; quando a fila esvazia, devolve texto vazio
//! (equivalente a "turno concluido").

use std::cell::RefCell;

use rex_core::{LlmClient, LlmRequest, LlmResponse, RexResult, ToolCall, Usage};

/// Modelo roteirizado: a suite inteira roda sem rede.
pub struct ScriptedLlm {
    script: RefCell<Vec<LlmResponse>>,
    /// Tamanho (chars) do contexto enviado em cada chamada - metrica de gasto de prompt.
    prompt_sizes: RefCell<Vec<usize>>,
}

impl ScriptedLlm {
    pub fn new(script: Vec<LlmResponse>) -> Self {
        Self {
            script: RefCell::new(script),
            prompt_sizes: RefCell::new(Vec::new()),
        }
    }

    /// Monta uma resposta que pede ferramentas (uma volta tipica).
    pub fn tool_turn(content: &str, calls: Vec<ToolCall>) -> LlmResponse {
        LlmResponse {
            content: content.to_string(),
            tool_calls: calls,
            usage: Usage {
                prompt_tokens: 100,
                completion_tokens: 20,
                cached_tokens: 0,
            },
        }
    }

    /// Monta uma resposta final em texto.
    pub fn answer(content: &str) -> LlmResponse {
        LlmResponse {
            content: content.to_string(),
            tool_calls: Vec::new(),
            usage: Usage {
                prompt_tokens: 100,
                completion_tokens: 50,
                cached_tokens: 0,
            },
        }
    }

    /// Quantas vezes o modelo foi chamado.
    pub fn call_count(&self) -> usize {
        self.prompt_sizes.borrow().len()
    }

    /// Tamanho do contexto (em chars) de cada chamada: mostra o custo do loop.
    pub fn prompt_sizes(&self) -> Vec<usize> {
        self.prompt_sizes.borrow().clone()
    }
}

impl LlmClient for ScriptedLlm {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        let total: usize = req.messages.iter().map(|m| m.content.chars().count()).sum();
        self.prompt_sizes.borrow_mut().push(total);
        let mut script = self.script.borrow_mut();
        if script.is_empty() {
            return Ok(LlmResponse::default());
        }
        Ok(script.remove(0))
    }
}
