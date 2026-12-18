//! Cache de resultado de ferramenta por argumento normalizado (F7.3).
//!
//! Por que existe: o gate de cobertura (`rex-readstate`) barra **releitura** do que ja
//! esta no contexto, mas nao barra a **re-execucao** de uma chamada identica quando o
//! grant sumiu (compactacao) ou quando a entrega foi parcial (`web_fetch` cortado por
//! `max_chars` deixa a pagina incompleta -> pedir de novo era baixar de novo). O cache
//! resolve isso: mesma chamada, mesmo resultado, zero rede/zero disco.
//!
//! Regras (ADR-016):
//! - **Chave canonica**: nome + argumentos serializados. `serde_json::Value` sem a
//!   feature `preserve_order` guarda objetos em `BTreeMap`, entao `{a,b}` e `{b,a}`
//!   produzem a mesma string — argumento em ordem diferente e cache hit.
//! - **So ferramentas puras** entram (`CACHEABLE`). `write_file`, `edit_file`,
//!   `run_command` e `batch` tem efeito colateral e nunca sao cacheados.
//! - **Qualquer acao limpa o cache**: `action == true` significa que o disco mudou,
//!   e resultado purvo de disco poderia estar velho.
//! - **Hit devolve `novelty = false`**: a informacao ja era conhecida. Isso alimenta a
//!   estagnacao do orcamento — repetir a mesma chamada deixa de zerar a trava.
//! - Saida bloqueada ou vazia nao entra: o bloqueio depende da cobertura do momento
//!   (pode virar `Allow` depois da compactacao) e nao do disco.

use std::collections::BTreeMap;

use crate::registry::ToolOutput;

/// Ferramentas cujo resultado e funcao apenas do disco/rede e do argumento.
pub const CACHEABLE: [&str; 5] = [
    "list_files",
    "read_file",
    "read_files",
    "search_text",
    "web_fetch",
];

/// Teto de entradas de um turno. Ao encher, o cache e descartado (turno curto nao
/// precisa de politica de eviccao: a memoria e desprezivel e o custo de recomecar e zero).
pub const MAX_ENTRIES: usize = 64;

/// Marcador que entra no topo do texto devolvido em um hit.
pub const HIT_MARKER: &str =
    "[cache] resultado identico ao de uma chamada anterior neste turno (nao re-executou)\n";

pub fn is_cacheable(name: &str) -> bool {
    CACHEABLE.contains(&name)
}

/// Chave canonica da chamada (nome + argumentos em ordem determinista).
pub fn key(name: &str, args: &serde_json::Value) -> String {
    let canonical = serde_json::to_string(args).unwrap_or_else(|_| "null".to_string());
    format!("{name}\u{1f}{canonical}")
}

/// Cache de um turno. Nunca atravessa turnos: e criado no `run_turn` e descartado no fim.
#[derive(Debug, Default)]
pub struct ToolCache {
    entries: BTreeMap<String, ToolOutput>,
}

impl ToolCache {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    pub fn get(&self, key: &str) -> Option<&ToolOutput> {
        self.entries.get(key)
    }

    /// Guarda o resultado se ele for elegivel (`cacheable` ja foi checado pelo chamador).
    /// Bloqueio, acao, erro sem conteudo e resultado ja marcado como hit nao entram.
    pub fn insert(&mut self, key: String, out: &ToolOutput) {
        // Falha (`novelty = false` em `ToolOutput::failure`) tambem nao entra: erro de
        // rede/disco costuma ser transitorio, repetir a chamada e a acao certa.
        if out.blocked || out.action || out.content.is_empty() || !out.novelty {
            return;
        }
        if self.entries.len() >= MAX_ENTRIES {
            self.entries.clear();
        }
        self.entries.insert(key, out.clone());
    }

    pub fn clear(&mut self) {
        self.entries.clear();
    }

    /// Resultado entregue ao modelo em um hit: mesmo texto, com o marcador no topo,
    /// `cached = true` e `novelty = false` (nada novo foi aprendido).
    pub fn hit(cached: &ToolOutput) -> ToolOutput {
        let mut out = cached.clone();
        out.cached = true;
        out.novelty = false;
        out.blocked = false;
        out.action = false;
        out.content = format!("{HIT_MARKER}{}", cached.content);
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn chave_e_canonica_independente_da_ordem_dos_argumentos() {
        let a = json!({"path": "x.rs", "limit": 10});
        let b = json!({"limit": 10, "path": "x.rs"});
        assert_eq!(key("read_file", &a), key("read_file", &b));
    }

    #[test]
    fn chave_distingue_argumento_e_ferramenta() {
        let a = json!({"path": "x.rs"});
        let b = json!({"path": "y.rs"});
        assert_ne!(key("read_file", &a), key("read_file", &b));
        assert_ne!(key("read_file", &a), key("list_files", &a));
    }

    #[test]
    fn so_ferramentas_puras_sao_cacheaveis() {
        assert!(is_cacheable("web_fetch"));
        assert!(is_cacheable("read_file"));
        assert!(!is_cacheable("write_file"));
        assert!(!is_cacheable("edit_file"));
        assert!(!is_cacheable("run_command"));
        assert!(!is_cacheable("batch"));
    }

    #[test]
    fn hit_nao_e_novidade_e_vem_marcado() {
        let original = ToolOutput::text("conteudo");
        let h = ToolCache::hit(&original);
        assert!(h.cached);
        assert!(!h.novelty, "hit nao pode zerar a estagnacao");
        assert!(h.content.starts_with("[cache]"), "{}", h.content);
        assert!(
            h.content.ends_with("conteudo"),
            "o texto original tem de estar inteiro"
        );
    }

    #[test]
    fn bloqueado_e_acao_nao_entram_no_cache() {
        let mut c = ToolCache::new();
        c.insert("k1".into(), &ToolOutput::blocked("LEITURA BLOQUEADA: x"));
        c.insert(
            "k2".into(),
            &ToolOutput {
                content: "escrito".into(),
                action: true,
                ..Default::default()
            },
        );
        c.insert("k3".into(), &ToolOutput::failure("x", "erro"));
        assert!(
            c.is_empty(),
            "bloqueio/acao/falha nao sao cacheaveis: {c:?}"
        );
    }

    #[test]
    fn acao_limpa_o_cache() {
        let mut c = ToolCache::new();
        c.insert("k".into(), &ToolOutput::text("antes"));
        assert_eq!(c.len(), 1);
        c.clear();
        assert!(
            c.is_empty(),
            "depois de uma acao o disco mudou: cache invalido"
        );
    }

    #[test]
    fn cache_cheio_e_descartado_sem_perder_a_insercao_nova() {
        let mut c = ToolCache::new();
        for i in 0..(MAX_ENTRIES + 5) {
            c.insert(format!("k{i}"), &ToolOutput::text(format!("v{i}")));
        }
        assert!(c.len() <= MAX_ENTRIES);
        assert!(
            c.get(&format!("k{}", MAX_ENTRIES + 4)).is_some(),
            "a insercao mais nova tem de estar la"
        );
    }
}
