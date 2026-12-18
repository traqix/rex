//! Cache de resultado de ferramenta por argumento normalizado (F7.3, F8.2).
//!
//! Por que existe: o gate de cobertura (`rex-readstate`) barra **releitura** do que ja
//! esta no contexto, mas nao barra a **re-execucao** de uma chamada identica quando o
//! grant sumiu (compactacao), quando a entrega foi parcial (`web_fetch` cortado por
//! `max_chars` deixa a pagina incompleta -> pedir de novo era baixar de novo) ou entre
//! turnos (o turno 2 relê o mesmo `Cargo.toml` que o turno 1 já leu). O cache resolve
//! isso: mesma chamada, mesmo disco, mesmo resultado, zero rede/zero disco.
//!
//! Regras (ADR-016, ADR-046):
//! - **Chave canonica**: nome + argumentos serializados. `serde_json::Value` sem a
//!   feature `preserve_order` guarda objetos em `BTreeMap`, entao `{a,b}` e `{b,a}`
//!   produzem a mesma string — argumento em ordem diferente e cache hit. O `max_chars`
//!   do `web_fetch` entra na chave (faz parte dos argumentos): pedir a mesma pagina com
//!   outro teto e' outra chamada.
//! - **So ferramentas puras** entram (`CACHEABLE`). `write_file`, `edit_file`,
//!   `run_command` e `batch` tem efeito colateral e nunca sao cacheados.
//! - **Versao por arquivo**: leitura de disco grava a impressao digital `(mtime_ms,
//!   size)` de cada arquivo-fonte tocado; o `get` confere a impressao digital com a de
//!   agora — arquivo mudou, entrada velha (so aquela). `web_fetch` nao e' do disco: a
//!   versao e' o proprio argumento.
//! - **Acao invalida so o que toca**: `write_file`/`edit_file` derrubam as entradas
//!   daquele caminho (e nada mais); `run_command` derruba tudo que veio do disco (o
//!   comando pode ter mexido em qualquer arquivo) e preserva `web_fetch`. O cache
//!   **atravessa turnos**: quem o guarda e' o `Agent`/`TurnService`, nao o turno.
//! - **LRU de verdade**: ao encher, sai a entrada **menos recentemente usada** (nao
//!   `clear()`). `MAX_ENTRIES` e' o teto.
//! - **Hit devolve `novelty = false`**: a informacao ja era conhecida. Isso alimenta a
//!   estagnacao do orcamento — repetir a mesma chamada deixa de zerar a trava.
//! - Saida bloqueada ou vazia nao entra: o bloqueio depende da cobertura do momento
//!   (pode virar `Allow` depois da compactacao) e nao do disco. Falha (`failure`) tambem
//!   nao entra: erro de rede/disco costuma ser transitorio, repetir e' a acao certa.

use std::collections::HashMap;

use crate::registry::ToolOutput;

/// Ferramentas cujo resultado e funcao apenas do disco/rede e do argumento.
pub const CACHEABLE: [&str; 5] = [
    "list_files",
    "read_file",
    "read_files",
    "search_text",
    "web_fetch",
];

/// Ferramentas cujo resultado e' funcao de **um** arquivo conhecido (`path` no argumento).
/// Sao as que a invalidacao fina consegue derrubar sem tocar no resto do cache.
pub const PATH_SCOPED: [&str; 4] = ["read_file", "read_files", "list_files", "search_text"];

/// Teto de entradas do cache. Ao encher, sai a menos recentemente usada (LRU, F8.2).
pub const MAX_ENTRIES: usize = 64;

/// Marcador que entra no topo do texto devolvido em um hit.
pub const HIT_MARKER: &str =
    "[cache] resultado identico ao de uma chamada anterior (nao re-executou)\n";

pub fn is_cacheable(name: &str) -> bool {
    CACHEABLE.contains(&name)
}

/// A ferramenta le' do disco? (`web_fetch` nao: vem da rede, e a versao e' o argumento).
pub fn is_disk_tool(name: &str) -> bool {
    is_cacheable(name) && name != "web_fetch"
}

/// Chave canonica da chamada (nome + argumentos em ordem determinista).
///
/// `max_chars` ja esta dentro dos argumentos, entao `web_fetch` com tetos diferentes
/// tem chaves diferentes; esta funcao existe para o resto do codigo nao precisar saber disso.
pub fn key(name: &str, args: &serde_json::Value) -> String {
    let canonical = serde_json::to_string(args).unwrap_or_else(|_| "null".to_string());
    format!("{name}\u{1f}{canonical}")
}

/// Impressao digital de um arquivo-fonte: o que muda quando o arquivo muda.
///
/// `(mtime_ms, size)`: barato (um `stat`), sem ler o conteudo. Um arquivo reescrito com
/// o mesmo tamanho ainda muda o `mtime`; um arquivo tocado sem mudar bytes gera um
/// miss (aceitavel: errar para o lado de reler e' seguro).
pub type Stamp = (u64, u64);

/// Uma entrada do cache: o resultado + a versao do que o produziu.
#[derive(Debug, Clone)]
struct Entry {
    out: ToolOutput,
    /// Impressao digital dos arquivos-fonte que a chamada leu (vazio = nao depende de
    /// disco: `web_fetch`, ou uma leitura que nao tocou arquivo nenhum).
    stamps: Vec<(String, Stamp)>,
    /// Contador monotonico de uso: o menor valor e' o LRU.
    used: u64,
}

/// Cache de resultados de ferramenta. **Atravessa turnos** (F8.2): vive no `Agent`.
#[derive(Debug, Default)]
pub struct ToolCache {
    entries: HashMap<String, Entry>,
    clock: u64,
    /// Motivo do ultimo miss provocado por versao (metrica/diagnostico).
    stale_evictions: u64,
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

    /// Quantas entradas foram derrubadas por versao (arquivo mudou) ou invalidacao.
    pub fn stale_evictions(&self) -> u64 {
        self.stale_evictions
    }

    /// Guarda o resultado se ele for elegivel (`is_cacheable` ja foi checado pelo chamador).
    /// Bloqueio, acao, erro sem conteudo e resultado ja marcado como hit nao entram.
    ///
    /// `stamps` e a impressao digital do que a chamada leu (vazio para `web_fetch`).
    pub fn insert(&mut self, key: String, out: &ToolOutput, stamps: Vec<(String, Stamp)>) {
        // Falha (`novelty = false` em `ToolOutput::failure`) tambem nao entra: erro de
        // rede/disco costuma ser transitorio, repetir a chamada e a acao certa.
        if out.blocked || out.action || out.content.is_empty() || !out.novelty {
            return;
        }
        self.clock += 1;
        self.entries.insert(
            key,
            Entry {
                out: out.clone(),
                stamps,
                used: self.clock,
            },
        );
        self.evict_lru();
    }

    /// Tira a entrada menos recentemente usada ate' caber em `MAX_ENTRIES` (LRU, F8.2).
    fn evict_lru(&mut self) {
        while self.entries.len() > MAX_ENTRIES {
            let Some(victim) = self
                .entries
                .iter()
                .min_by_key(|(_, e)| e.used)
                .map(|(k, _)| k.clone())
            else {
                break;
            };
            self.entries.remove(&victim);
        }
    }

    /// Resultado guardado, **se a versao ainda vale**.
    ///
    /// `stamp_of` devolve a impressao digital atual de um caminho (`None` = o arquivo
    /// sumiu). Entrada cuja versao mudou e' removida e conta como miss: quem chama
    /// re-executa a ferramenta (leitura barata, e o resultado esta' novo).
    pub fn get_fresh(
        &mut self,
        key: &str,
        stamp_of: &dyn Fn(&str) -> Option<Stamp>,
    ) -> Option<&ToolOutput> {
        let stale = match self.entries.get(key) {
            Some(e) => e
                .stamps
                .iter()
                .any(|(path, s)| stamp_of(path).as_ref() != Some(s)),
            None => return None,
        };
        if stale {
            self.entries.remove(key);
            self.stale_evictions += 1;
            return None;
        }
        self.clock += 1;
        let clock = self.clock;
        let entry = self.entries.get_mut(key)?;
        entry.used = clock;
        Some(&entry.out)
    }

    /// Leitura pura do cache, sem conferir versao (usado pelos testes e por diagnosticos).
    pub fn get(&self, key: &str) -> Option<&ToolOutput> {
        self.entries.get(key).map(|e| &e.out)
    }

    /// Derruba as entradas que tocaram `path` (invalicao fina de acao, F8.2).
    ///
    /// `write_file`/`edit_file` de `a.rs` nao invalidam a leitura cacheada de `b.rs`:
    /// antes, qualquer acao limpava o cache inteiro. Tres casos derrubam a entrada:
    ///
    /// 1. a chave cita o caminho (leitura direta de `a.rs`);
    /// 2. a versao gravada inclui `a.rs`;
    /// 3. o **escopo alcanca** `a.rs`: a chave nao tem `path` (busca no workspace
    ///    inteiro) ou tem um `path` que e' diretorio ancestral (`src` alcanca
    ///    `src/a.rs`). Sem isto, uma `search_text` sem `path` continuava "valida"
    ///    depois de um arquivo novo aparecer — justamente o caso em que ela mente.
    pub fn invalidate_path(&mut self, path: &str) -> usize {
        let norm = normalize_path(path);
        let before = self.entries.len();
        self.entries.retain(|k, e| {
            let direct = k.contains(&norm) || k.contains(path);
            let by_stamp = e.stamps.iter().any(|(p, _)| p == &norm || p == path);
            let reaches = scope_reaches(k, &norm);
            !(direct || by_stamp || reaches)
        });
        before - self.entries.len()
    }

    /// Derruba tudo que veio do disco e preserva o que veio da rede (`web_fetch`).
    ///
    /// E' o que um `run_command` pede: o comando pode ter mexido em qualquer arquivo,
    /// entao nenhuma leitura de disco continua confiavel — mas a pagina baixada nao
    /// muda por causa de um comando local.
    pub fn invalidate_disk(&mut self) -> usize {
        let before = self.entries.len();
        self.entries
            .retain(|k, _| k.starts_with("web_fetch\u{1f}"));
        before - self.entries.len()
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

/// O escopo de uma chamada cacheada **alcanca** o arquivo alterado?
///
/// Uma chamada de disco sem `path` (ou com `path` vazio / `.`) varre o workspace
/// inteiro: qualquer arquivo novo ou alterado pode mudar o resultado dela, entao ela
/// e' invalidada. Uma chamada com `path` de diretorio ancestral (`src`) tambem alcanca
/// `src/a.rs`. `web_fetch` nunca e' alcancado: vem da rede.
fn scope_reaches(key: &str, changed: &str) -> bool {
    let Some((name, rest)) = key.split_once('\u{1f}') else {
        return false;
    };
    if !is_disk_tool(name) {
        return false;
    }
    let args: serde_json::Value = match serde_json::from_str(rest) {
        Ok(v) => v,
        Err(_) => return true, // chave que nao parseia: invalidar e' o lado seguro
    };
    let scope = match args.get("path").and_then(|p| p.as_str()) {
        None => return true, // sem `path` = workspace inteiro
        Some(p) => normalize_path(p),
    };
    if scope.is_empty() || scope == "." {
        return true;
    }
    // `src` alcanca `src/a.rs`, mas `src2` nao alcanca `src/a.rs`.
    changed == scope
        || changed
            .strip_prefix(scope.as_str())
            .is_some_and(|tail| tail.starts_with('/'))
}

/// Caminho normalizado para comparacao (barras invertidas viram `/`, sem `./` inicial).
pub fn normalize_path(path: &str) -> String {
    path.replace('\\', "/")
        .trim_start_matches("./")
        .to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn stamp_now(n: u64) -> impl Fn(&str) -> Option<Stamp> {
        move |_| Some((n, 10))
    }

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

    /// F8.2: o teto do `web_fetch` faz parte da chamada — mesma pagina com outro
    /// `max_chars` e' outra chave (antes o comentario prometia isso e a chave nao tinha).
    #[test]
    fn max_chars_do_web_fetch_entra_na_chave() {
        let a = json!({"url": "https://x.dev", "max_chars": 4000});
        let b = json!({"url": "https://x.dev", "max_chars": 8000});
        assert_ne!(key("web_fetch", &a), key("web_fetch", &b));
        assert!(key("web_fetch", &a).contains("4000"));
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
        c.insert("k1".into(), &ToolOutput::blocked("LEITURA BLOQUEADA: x"), vec![]);
        c.insert(
            "k2".into(),
            &ToolOutput {
                content: "escrito".into(),
                action: true,
                ..Default::default()
            },
            vec![],
        );
        c.insert("k3".into(), &ToolOutput::failure("x", "erro"), vec![]);
        assert!(
            c.is_empty(),
            "bloqueio/acao/falha nao sao cacheaveis: {c:?}"
        );
    }

    /// F8.2: ao encher, sai a menos recentemente usada — nao o cache inteiro.
    #[test]
    fn cache_cheio_evicta_o_menos_recente_e_preserva_o_resto() {
        let mut c = ToolCache::new();
        for i in 0..MAX_ENTRIES {
            c.insert(format!("k{i}"), &ToolOutput::text(format!("v{i}")), vec![]);
        }
        // `k0` e' o mais antigo; usar `k1` o torna mais recente que `k0`.
        assert!(c.get_fresh("k1", &stamp_now(1)).is_some());
        c.insert("novo".into(), &ToolOutput::text("vn"), vec![]);
        assert_eq!(c.len(), MAX_ENTRIES, "o teto e' respeitado");
        assert!(c.get("k0").is_none(), "o LRU (k0) tem de sair");
        assert!(c.get("k1").is_some(), "quem acabou de ser usado fica");
        assert!(c.get("novo").is_some(), "a insercao nova entra");
    }

    /// F8.2: versao por arquivo — disco igual e' hit, disco mudado e' miss.
    #[test]
    fn versao_do_arquivo_decide_hit_ou_miss() {
        let mut c = ToolCache::new();
        c.insert(
            "k".into(),
            &ToolOutput::text("conteudo"),
            vec![("src/a.rs".to_string(), (100, 10))],
        );
        assert!(
            c.get_fresh("k", &|_| Some((100, 10))).is_some(),
            "mesma versao = hit"
        );
        assert!(
            c.get_fresh("k", &|_| Some((200, 10))).is_none(),
            "mtime mudou = miss"
        );
        assert_eq!(c.stale_evictions(), 1, "a entrada velha sai do cache");
        assert!(c.is_empty());
        // Arquivo apagado tambem e' miss.
        c.insert(
            "k".into(),
            &ToolOutput::text("conteudo"),
            vec![("src/a.rs".to_string(), (100, 10))],
        );
        assert!(c.get_fresh("k", &|_| None).is_none());
    }

    /// F8.2: invalidacao fina — editar `a.rs` nao derruba a leitura de `b.rs`.
    #[test]
    fn acao_invalida_so_o_caminho_tocado() {
        let mut c = ToolCache::new();
        let ka = key("read_file", &json!({"path": "src/a.rs"}));
        let kb = key("read_file", &json!({"path": "src/b.rs"}));
        c.insert(
            ka.clone(),
            &ToolOutput::text("a"),
            vec![("src/a.rs".into(), (1, 1))],
        );
        c.insert(
            kb.clone(),
            &ToolOutput::text("b"),
            vec![("src/b.rs".into(), (1, 1))],
        );
        assert_eq!(c.invalidate_path("src/a.rs"), 1);
        assert!(c.get(&ka).is_none(), "a.rs saiu");
        assert!(c.get(&kb).is_some(), "b.rs fica (nada o tocou)");
    }

    /// F8.2: `run_command` derruba o que veio do disco mas preserva `web_fetch`.
    #[test]
    fn comando_invalida_disco_e_preserva_web() {
        let mut c = ToolCache::new();
        let kf = key("read_file", &json!({"path": "src/a.rs"}));
        let kw = key("web_fetch", &json!({"url": "https://x.dev"}));
        c.insert(kf.clone(), &ToolOutput::text("a"), vec![("src/a.rs".into(), (1, 1))]);
        c.insert(kw.clone(), &ToolOutput::text("pagina"), vec![]);
        assert_eq!(c.invalidate_disk(), 1);
        assert!(c.get(&kf).is_none(), "leitura de disco nao vale mais");
        assert!(c.get(&kw).is_some(), "a rede nao muda por comando local");
    }

    #[test]
    fn normaliza_barras_do_windows() {
        assert_eq!(normalize_path(".\\src\\a.rs"), "src/a.rs");
        assert_eq!(normalize_path("./src/a.rs"), "src/a.rs");
        assert_eq!(normalize_path("src/a.rs"), "src/a.rs");
    }

    /// F8.2 (correcao): uma busca com escopo mais largo tem de cair junto.
    ///
    /// `search_text(pattern)` sem `path` varre o workspace inteiro: escrever `crates/x.rs`
    /// pode mudar a resposta dela, mesmo que a chave nao cite o arquivo. Antes so a
    /// comparacao literal de caminho derrubava, e a busca devolvia resultado velho.
    #[test]
    fn busca_de_escopo_largo_cai_quando_o_arquivo_muda() {
        let mut c = ToolCache::new();
        let kroot = key("search_text", &json!({"pattern": "retry"}));
        let kdir = key("search_text", &json!({"pattern": "retry", "path": "crates"}));
        let kfile = key("search_text", &json!({"pattern": "retry", "path": "crates/outro.rs"}));
        c.insert(kroot.clone(), &ToolOutput::text("hit no workspace"), vec![]);
        c.insert(kdir.clone(), &ToolOutput::text("hit em crates"), vec![]);
        c.insert(kfile.clone(), &ToolOutput::text("hit em outro"), vec![]);

        // `crates/a.rs` esta' dentro de `crates` e do workspace, mas nao de `outro.rs`.
        let n = c.invalidate_path("crates/a.rs");
        assert_eq!(n, 2, "a busca global e a de `crates` caem");
        assert!(c.get(&kroot).is_none(), "busca global nao pode mentir");
        assert!(c.get(&kdir).is_none(), "busca dentro de crates tambem nao");
        assert!(c.get(&kfile).is_some(), "busca em outro.rs nao foi afetada");
    }

    /// O inverso: escrever num arquivo que a busca nao alcanca nao derruba nada,
    /// e ler um arquivo especifico continua valendo (a invalidacao e' fina, nao total).
    #[test]
    fn escrita_fora_do_escopo_preserva_a_busca() {
        let mut c = ToolCache::new();
        let kdir = key("search_text", &json!({"pattern": "x", "path": "crates"}));
        let kread = key("read_file", &json!({"path": "docs/guia.md"}));
        c.insert(kdir.clone(), &ToolOutput::text("busca"), vec![]);
        c.insert(kread.clone(), &ToolOutput::text("guia"), vec![]);
        assert_eq!(c.invalidate_path("docs/guia.md"), 1, "so a leitura cai");
        assert!(c.get(&kdir).is_some(), "crates/ nao foi tocado");
        assert!(c.get(&kread).is_none());
    }
}
