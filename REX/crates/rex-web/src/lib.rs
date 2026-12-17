//! `rex-web` - pipeline web: validacao SSRF, charset, extracao de texto, blocos `§`,
//! selecao por orcamento e o `webplan` (URL citada no pedido -> contexto antes do LLM).

pub mod blocks;
pub mod charset;
pub mod extract;
pub mod plan;
pub mod ssrf;

#[cfg(feature = "http")]
pub mod fetch;

pub use blocks::{format_for_llm, select, to_blocks, Block, Selection};
pub use extract::{extract, Document, Link};
pub use plan::{extract_urls, plan_web, WebPlan, WEB_PLAN_CHARS};
pub use ssrf::validate_url;

/// Fetcher padrao: HTTP real quando a feature `http` esta ligada, senao `NoNetworkFetcher`.
pub fn default_fetcher() -> std::sync::Arc<dyn rex_core::Fetcher> {
    #[cfg(feature = "http")]
    {
        std::sync::Arc::new(fetch::HttpFetcher::new())
    }
    #[cfg(not(feature = "http"))]
    {
        std::sync::Arc::new(rex_core::NoNetworkFetcher)
    }
}
