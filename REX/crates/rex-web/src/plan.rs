//! `webplan`: URL citada no pedido -> fetch -> limpeza -> blocos -> contexto antes do LLM.
//!
//! Espelha o `webplan.py` do harness Python: o harness **nao espera** o modelo pedir a
//! pagina quando o usuario ja citou a URL no pedido.

use rex_core::keys::{normalize_url, web_key};
use rex_core::{FetchRequest, Fetcher, Grant, RexConfig};

use crate::blocks::{format_for_llm, select, to_blocks};
use crate::charset::decode;
use crate::extract::extract;
use crate::ssrf::validate_url;

/// Orcamento default do bloco web antecipado.
pub const WEB_PLAN_CHARS: usize = 6_000;
/// Piso por URL: abaixo disso a pagina nao paga o custo do contexto.
pub const MIN_URL_CHARS: usize = 600;

/// Resultado do `webplan`: texto pronto para `messages[0]` + grants de cobertura.
#[derive(Debug, Clone, Default)]
pub struct WebPlan {
    pub text: String,
    /// URLs efetivamente entregues.
    pub urls: Vec<String>,
    pub grants: Vec<Grant>,
    pub chars: usize,
    /// Falhas em uma linha (o modelo sabe que foi tentado e nao repete).
    pub failures: Vec<String>,
}

impl WebPlan {
    pub fn is_empty(&self) -> bool {
        self.text.trim().is_empty()
    }
}

/// Extrai URLs `http(s)://` do pedido, sem pontuacao colada, deduplicadas.
pub fn extract_urls(query: &str, max: usize) -> Vec<String> {
    const TERMINATORS: [char; 8] = [' ', '\t', '\n', '\r', '"', '\'', '<', '>'];
    let mut out: Vec<String> = Vec::new();
    if max == 0 {
        return out;
    }
    let mut i = 0usize;
    while i < query.len() && out.len() < max {
        let rest = &query[i..];
        let hit = rest.starts_with("https://") || rest.starts_with("http://");
        if !hit {
            i += query[i..].chars().next().map(|c| c.len_utf8()).unwrap_or(1);
            continue;
        }
        let end_rel = rest
            .char_indices()
            .find(|(_, c)| TERMINATORS.contains(c) || matches!(c, ')' | ']' | '}' | ',' | ';'))
            .map(|(j, _)| j)
            .unwrap_or(rest.len());
        let raw = &rest[..end_rel];
        let cleaned = raw.trim_end_matches(|c: char| {
            matches!(
                c,
                '.' | ',' | ';' | ':' | '!' | '?' | '*' | ')' | ']' | '}' | '"' | '\''
            )
        });
        if cleaned.len() > 8 {
            let key = normalize_url(cleaned);
            if !out.iter().any(|u| normalize_url(u) == key) {
                out.push(cleaned.to_string());
            }
        }
        i += end_rel.max(1);
    }
    out
}

/// Baixa e limpa as URLs citadas no pedido, dentro de `cfg.web_plan_chars`.
pub fn plan_web(query: &str, cfg: &RexConfig, fetcher: &dyn Fetcher) -> WebPlan {
    let mut plan = WebPlan::default();
    if !cfg.web_enabled {
        return plan;
    }
    let urls = extract_urls(query, cfg.web_max_plan_urls);
    if urls.is_empty() {
        return plan;
    }

    let mut body = String::new();
    let mut remaining = cfg.web_plan_chars;
    let n = urls.len();
    for (idx, url) in urls.iter().enumerate() {
        let slots = n - idx;
        if remaining < MIN_URL_CHARS {
            plan.failures
                .push("[plano web cortado pelo orcamento]".to_string());
            break;
        }
        let per_url = (remaining / slots.max(1)).max(MIN_URL_CHARS);
        let valid = match validate_url(url, cfg.allow_private_hosts) {
            Ok(v) => v,
            Err(e) => {
                plan.failures
                    .push(format!("[web_plan] url recusada: {url} - {e}"));
                continue;
            }
        };
        let req = FetchRequest {
            url: valid.clone(),
            timeout_ms: cfg.web_timeout_ms,
            max_bytes: cfg.web_max_bytes,
        };
        let resp = match fetcher.fetch(&req) {
            Ok(r) => r,
            Err(e) => {
                plan.failures
                    .push(format!("[web_plan] falha ao baixar {url}: {e}"));
                continue;
            }
        };
        let html = decode(&resp.body, &resp.content_type);
        let base = if resp.final_url.is_empty() {
            valid.clone()
        } else {
            resp.final_url.clone()
        };
        let doc = extract(&html, &base);
        let blocks = to_blocks(&doc.text);
        if blocks.is_empty() {
            plan.failures
                .push(format!("[web_plan] {url}: pagina sem texto util"));
            continue;
        }
        let sel = select(&blocks, per_url, None);
        let header = format!(
            "[web_plan] url={url} blocos={} entregues={}\n",
            sel.total, sel.delivered
        );
        let rendered = format_for_llm(&doc.title, &sel, per_url);
        let added = header.chars().count() + rendered.chars().count();
        body.push_str(&header);
        body.push_str(&rendered);
        body.push('\n');
        remaining = remaining.saturating_sub(added);
        plan.urls.push(url.clone());
        if sel.delivered > 0 {
            plan.grants.push(Grant {
                key: web_key(url),
                from: 1,
                to: sel.delivered as u32,
                total: sel.total as u32,
            });
        }
    }

    if body.is_empty() && plan.failures.is_empty() {
        return plan;
    }
    let mut text = String::from("PAGINA(S) WEB CITADA(S) NO PEDIDO\n");
    text.push_str(&body);
    for f in &plan.failures {
        text.push_str(f);
        text.push('\n');
    }
    plan.chars = text.chars().count();
    plan.text = text;
    plan
}

#[cfg(test)]
mod tests {
    use super::*;
    use rex_core::{FetchResponse, RexError, RexResult};

    struct FakeFetcher {
        body: Vec<u8>,
        calls: std::sync::atomic::AtomicUsize,
    }

    impl FakeFetcher {
        fn new(html: &str) -> Self {
            Self {
                body: html.as_bytes().to_vec(),
                calls: std::sync::atomic::AtomicUsize::new(0),
            }
        }

        fn calls(&self) -> usize {
            self.calls.load(std::sync::atomic::Ordering::Relaxed)
        }
    }

    impl Fetcher for FakeFetcher {
        fn fetch(&self, req: &FetchRequest) -> RexResult<FetchResponse> {
            self.calls
                .fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            Ok(FetchResponse {
                status: 200,
                body: self.body.clone(),
                content_type: "text/html; charset=utf-8".into(),
                final_url: req.url.clone(),
                truncated: false,
            })
        }
    }

    struct OffFetcher;
    impl Fetcher for OffFetcher {
        fn fetch(&self, _req: &FetchRequest) -> RexResult<FetchResponse> {
            Err(RexError::WebDisabled)
        }
    }

    const HTML: &str = "<html><head><title>Doc</title><script>var x=1;</script></head>\
        <body><nav><a href=\"/prox\">menu</a></nav><main><p>conteudo util do artigo</p>\
        <p>segundo paragrafo relevante</p></main><footer>rodape</footer></body></html>";

    #[test]
    fn extrai_url_do_pedido_sem_pontuacao() {
        let q = "leia https://exemplo.com/doc, e compare com (http://a.org/x).";
        let urls = extract_urls(q, 4);
        assert_eq!(urls, vec!["https://exemplo.com/doc", "http://a.org/x"]);
    }

    #[test]
    fn deduplica_urls_e_respeita_o_limite() {
        let q = "https://a.com/x https://a.com/x/ https://b.com https://c.com";
        assert_eq!(extract_urls(q, 2).len(), 2);
        assert_eq!(extract_urls("https://a.com/x https://a.com/x", 4).len(), 1);
    }

    #[test]
    fn plano_traz_texto_limpo_e_grants() {
        let cfg = RexConfig::default();
        let f = FakeFetcher::new(HTML);
        let plan = plan_web("veja https://exemplo.com/doc", &cfg, &f);
        assert!(plan.text.contains("PAGINA(S) WEB CITADA"), "{}", plan.text);
        assert!(
            plan.text.contains("conteudo util do artigo"),
            "{}",
            plan.text
        );
        assert!(
            !plan.text.contains("var x=1"),
            "script ficou: {}",
            plan.text
        );
        assert!(!plan.text.contains("rodape"), "footer ficou: {}", plan.text);
        assert!(plan.text.contains("§1"), "{}", plan.text);
        assert_eq!(plan.urls, vec!["https://exemplo.com/doc"]);
        assert_eq!(plan.grants.len(), 1);
        assert_eq!(plan.grants[0].key, web_key("https://exemplo.com/doc"));
        assert_eq!(f.calls(), 1);
    }

    #[test]
    fn web_desligado_nao_baixa_nada() {
        let cfg = RexConfig {
            web_enabled: false,
            ..Default::default()
        };
        let f = FakeFetcher::new(HTML);
        let plan = plan_web("veja https://exemplo.com/doc", &cfg, &f);
        assert!(plan.is_empty());
        assert_eq!(f.calls(), 0);
    }

    #[test]
    fn falha_de_rede_vira_uma_linha() {
        let cfg = RexConfig::default();
        let plan = plan_web("veja https://exemplo.com/doc", &cfg, &OffFetcher);
        assert!(plan.text.contains("falha ao baixar"), "{}", plan.text);
        assert!(plan.urls.is_empty());
        assert!(plan.grants.is_empty());
    }

    #[test]
    fn ssrf_bloqueia_localhost_no_plano() {
        let cfg = RexConfig::default();
        let f = FakeFetcher::new(HTML);
        let plan = plan_web("veja http://127.0.0.1:8765/admin", &cfg, &f);
        assert!(plan.text.contains("url recusada"), "{}", plan.text);
        assert_eq!(f.calls(), 0);
    }

    #[test]
    fn orcamento_limita_tamanho_do_plano() {
        let cfg = RexConfig {
            web_plan_chars: 700,
            ..Default::default()
        };
        let big = format!("<p>{}</p>", "palavra ".repeat(400));
        let f = FakeFetcher::new(&big);
        let plan = plan_web("https://exemplo.com/grande", &cfg, &f);
        assert!(
            plan.chars <= 700 + 400,
            "chars={} \n{}",
            plan.chars,
            plan.text
        );
    }
}
