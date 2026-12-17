//! `rex-llm` - cliente OpenAI-compativel (OpenRouter) atras da porta `LlmClient`,
//! mais o dublê `ScriptedLlm` que faz a suite rodar **offline**.

pub mod openrouter;
pub mod scripted;

pub use openrouter::OpenRouterClient;
pub use scripted::ScriptedLlm;
