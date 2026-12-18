//! Antecipacao deterministica: o que o pedido ja nomeia entra no contexto **antes** do LLM.
//!
//! Quatro fontes, nesta ordem de prioridade (ADR-002, ADR-013):
//! 1. arquivos citados no pedido, materializados inteiros (`messages[0]`, imune a compactacao);
//! 2. plano do indice (mapa, outline, simbolos, busca lexical);
//! 3. `webplan` - URLs citadas no pedido, baixadas e limpas;
//! 4. `actionplan` - intencao de escrita: passos prontos + comando de teste do projeto.

use rex_core::keys::file_key;
use rex_core::{Grant, RexConfig};
use rex_index::index::Index;
use rex_index::planner::ContextPlanner;
use rex_web::plan::plan_web;

use crate::actionplan::plan_action;

/// Bloco pronto para entrar em `messages[0]` + grants de cobertura.
#[derive(Debug, Clone, Default)]
pub struct Anticipation {
    pub text: String,
    pub grants: Vec<Grant>,
    pub files: Vec<String>,
    pub web_urls: Vec<String>,
    /// Passos de acao antecipados (write/edit + verificacao).
    pub action_steps: Vec<String>,
    /// Arquivo-alvo resolvido pelo plano de acao.
    pub action_target: Option<String>,
    /// Arquivos afetados pelo impacto calculado no plano do indice (ADR-020).
    pub impact_refs: usize,
    pub chars: usize,
}

impl Anticipation {
    pub fn is_empty(&self) -> bool {
        self.text.trim().is_empty()
    }
}

/// Monta a antecipacao inteira dentro de `cfg.context_chars`.
pub fn anticipate(index: &Index, cfg: &RexConfig, query: &str) -> Anticipation {
    let mut out = Anticipation::default();
    let mut budget = cfg.context_chars;

    // 1) arquivos citados: materializa inteiro (o modelo nao precisa pedir)
    let plan = ContextPlanner::plan(index, query, cfg);
    for path in plan.files_mentioned.iter().take(3) {
        let abs = cfg.workspace.join(path);
        let content = match std::fs::read_to_string(&abs) {
            Ok(c) => c,
            Err(_) => continue,
        };
        let lines = content.lines().count() as u32;
        let block = format!("\n=== ARQUIVO EM ESTUDO: {path} ({lines} linhas) ===\n{content}\n");
        let block_chars = block.chars().count();
        if block_chars > budget {
            continue;
        }
        budget -= block_chars;
        out.text.push_str(&block);
        out.files.push(path.clone());
        out.grants.push(Grant {
            key: file_key(path),
            from: 1,
            to: lines.max(1),
            total: lines.max(1),
        });
    }
    out.text.push_str(&plan.text);

    // 2) paginas citadas no pedido
    let fetcher = rex_web::default_fetcher();
    let web = plan_web(query, cfg, fetcher.as_ref());
    if !web.is_empty() {
        out.text.push_str(&web.text);
        out.web_urls = web.urls.clone();
        out.grants.extend(web.grants.clone());
    }

    // 3) plano de acao (write/edit + verificacao) - nao consome rede nem volta
    let action = plan_action(cfg, query);
    if !action.is_empty() {
        out.text.push_str(&action.text);
        out.action_steps = action.steps.clone();
        out.action_target = action.target.clone();
    }

    out.impact_refs = plan.impact_refs;
    out.chars = out.text.chars().count();
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn workspace(nome: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-antic-{nome}"));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("alvo.rs"), "fn um() {}\nfn dois() {}\n").unwrap();
        dir
    }

    #[test]
    fn arquivo_citado_entra_inteiro_e_gera_grant() {
        let dir = workspace("a");
        let index = Index::build(&dir).unwrap();
        let cfg = RexConfig::new(&dir);
        let ant = anticipate(&index, &cfg, "explique alvo.rs");
        assert!(
            ant.text.contains("ARQUIVO EM ESTUDO: alvo.rs"),
            "{}",
            ant.text
        );
        assert!(ant.text.contains("fn dois"), "{}", ant.text);
        assert_eq!(ant.files, vec!["alvo.rs".to_string()]);
        let g = ant
            .grants
            .iter()
            .find(|g| g.key == "file:alvo.rs")
            .expect("grant do arquivo");
        assert_eq!(g.total, 2);
    }

    #[test]
    fn plano_do_indice_vem_junto() {
        let dir = workspace("b");
        let index = Index::build(&dir).unwrap();
        let cfg = RexConfig::new(&dir);
        let ant = anticipate(&index, &cfg, "onde esta um");
        assert!(ant.text.contains("MAPA DO PROJETO"), "{}", ant.text);
    }

    #[test]
    fn web_desligado_nao_gera_bloco() {
        let dir = workspace("c");
        let index = Index::build(&dir).unwrap();
        let cfg = RexConfig {
            web_enabled: false,
            ..RexConfig::new(&dir)
        };
        let ant = anticipate(&index, &cfg, "leia https://example.com/x");
        assert!(ant.web_urls.is_empty(), "{:?}", ant.web_urls);
        assert!(!ant.text.contains("PAGINA"), "{}", ant.text);
    }
}
