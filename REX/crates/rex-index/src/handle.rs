//! `IndexHandle`: o indice **vivo** de um workspace (ADR-018).
//!
//! Um handle guarda o ultimo indice construido e so volta ao disco para o que mudou:
//! `refresh()` faz o stat da arvore (barato) e re-parseia apenas os arquivos cujo
//! `mtime` ou tamanho mudou. Quem decide *quando* chamar `refresh()` e o vigia
//! (`watch.rs`, ADR-019): `notify` nativo quando o sistema permite, polling como queda.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};

use crate::cache::IndexCache;
use crate::index::{BuildStats, Delta, Index};
use crate::refs::RefGraph;
use crate::watch::IndexWatcher;

struct State {
    index: Index,
    cache: IndexCache,
    generation: u64,
    last: Delta,
    /// Grafo de referencias do indice corrente (ADR-039). Construido sob demanda e
    /// reaproveitado enquanto a geracao nao muda: dentro de um turno a compactacao
    /// pode rodar dezenas de vezes e o grafo nao se mexe.
    graph: RefGraph,
    /// Geracao para a qual `graph` foi construido (`None` = nunca).
    graph_for: Option<u64>,
}

/// Indice compartilhado por turnos e pela casca (clonavel por `Arc`).
pub struct IndexHandle {
    root: PathBuf,
    cache_on: bool,
    state: Mutex<State>,
}

impl IndexHandle {
    /// Handle com cache em disco ligado (o normal).
    pub fn new(root: impl AsRef<Path>) -> Self {
        Self::with_cache(root, true)
    }

    /// `cache_on = false` forca varredura completa a cada `refresh()` (testes de cache off).
    pub fn with_cache(root: impl AsRef<Path>, cache_on: bool) -> Self {
        let root = root.as_ref().to_path_buf();
        let cache = if cache_on {
            IndexCache::load(&root).unwrap_or_default()
        } else {
            IndexCache::default()
        };
        Self {
            root,
            cache_on,
            state: Mutex::new(State {
                index: Index::default(),
                cache,
                generation: 0,
                last: Delta::default(),
                graph: RefGraph::default(),
                graph_for: None,
            }),
        }
    }

    /// Atualiza o indice. Devolve o que mudou (reusados x re-parseados x removidos).
    /// So escreve o cache em disco quando algo realmente mudou.
    pub fn refresh(&self) -> Delta {
        let mut st = self.lock();
        let prev = if self.cache_on { Some(&st.cache) } else { None };
        let (index, delta, next) = Index::build_with_cache(&self.root, prev);
        if self.cache_on && !delta.is_fresh() {
            // Falha de escrita nao importa: o cache e otimizacao, nunca correcao.
            let _ = next.save(&self.root);
        }
        st.index = index;
        st.cache = next;
        st.last = delta.clone();
        st.generation += 1;
        delta
    }

    /// Leitura sob lock, sem clonar o indice.
    pub fn read<R>(&self, f: impl FnOnce(&Index) -> R) -> R {
        let st = self.lock();
        f(&st.index)
    }

    /// Leitura do indice **com** o grafo de referencias, sem clonar (ADR-039).
    ///
    /// O grafo e construido na primeira leitura apos um `refresh()` e reaproveitado
    /// ate a geracao mudar - quem compacta muitas vezes no mesmo turno paga uma vez.
    pub fn read_graph<R>(&self, f: impl FnOnce(&Index, &RefGraph) -> R) -> R {
        let mut st = self.lock();
        if st.graph_for != Some(st.generation) {
            let fresh = RefGraph::build(&st.index);
            st.graph = fresh;
            st.graph_for = Some(st.generation);
        }
        f(&st.index, &st.graph)
    }

    /// Copia do indice (para quem precisa de posse, como a CLI).
    pub fn snapshot(&self) -> Index {
        self.lock().index.clone()
    }

    pub fn stats(&self) -> BuildStats {
        self.lock().index.stats.clone()
    }

    /// Conta quantos `refresh()` ja rodaram (o painel usa para saber que algo mudou).
    pub fn generation(&self) -> u64 {
        self.lock().generation
    }

    pub fn last_delta(&self) -> Delta {
        self.lock().last.clone()
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    /// Liga o vigia do indice (ADR-019): motor **nativo** (`notify`) quando o sistema
    /// permite, senao polling de metadados a cada `interval_ms`.
    ///
    /// O thread morre junto com o `Arc<IndexWatcher>` (o `drop` espera ele sair).
    pub fn start_watch(self: &Arc<Self>, interval_ms: u64) -> Arc<IndexWatcher> {
        match IndexWatcher::start_native(Arc::clone(self)) {
            Some(w) => w,
            None => IndexWatcher::start_polling(Arc::clone(self), interval_ms),
        }
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        // Um panic em outro thread nao pode envenenar o indice: recupera o estado.
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_root(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-handle-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("src")).unwrap();
        std::fs::write(dir.join("src/a.rs"), "pub fn alpha() {}\n").unwrap();
        dir
    }

    #[test]
    fn segundo_refresh_nao_reparseia_nada() {
        let dir = temp_root("reuso");
        let h = IndexHandle::new(&dir);
        let d1 = h.refresh();
        assert!(d1.parsed >= 1, "primeira varredura parseia: {d1:?}");
        let d2 = h.refresh();
        assert_eq!(d2.parsed, 0, "nada mudou: {d2:?}");
        assert!(d2.reused >= 1, "reusou do cache: {d2:?}");
        assert!(d2.is_fresh());
        assert_eq!(h.stats().symbols, 1);
        assert_eq!(h.generation(), 2);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn arquivo_novo_entra_e_apagado_sai() {
        let dir = temp_root("muda");
        let h = IndexHandle::new(&dir);
        h.refresh();
        std::fs::write(
            dir.join("src/b.rs"),
            "pub fn beta() {}\npub fn gamma() {}\n",
        )
        .unwrap();
        let d = h.refresh();
        assert_eq!(d.parsed, 1, "so o novo: {d:?}");
        assert_eq!(h.stats().symbols, 3);
        std::fs::remove_file(dir.join("src/b.rs")).unwrap();
        let d = h.refresh();
        assert_eq!(d.removed, 1, "o apagado sai: {d:?}");
        assert_eq!(h.stats().symbols, 1);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn cache_em_disco_vale_entre_sessoes() {
        let dir = temp_root("disco");
        {
            let h = IndexHandle::new(&dir);
            h.refresh();
            assert!(
                IndexCache::path_of(&dir).exists(),
                "cache gravado em .rex/index.json"
            );
        }
        let h2 = IndexHandle::new(&dir);
        let d = h2.refresh();
        assert_eq!(d.parsed, 0, "sessao nova reaproveita o cache: {d:?}");
        assert!(d.reused >= 1, "{d:?}");
        assert_eq!(
            h2.stats().symbols,
            1,
            "os simbolos vem do cache, nao do arquivo"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn cache_desligado_varre_sempre() {
        let dir = temp_root("off");
        let h = IndexHandle::with_cache(&dir, false);
        h.refresh();
        let d = h.refresh();
        assert!(d.parsed >= 1, "sem cache, parseia de novo: {d:?}");
        assert_eq!(d.reused, 0);
        assert!(
            !IndexCache::path_of(&dir).exists(),
            "nao grava com cache off"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn vigia_atualiza_sozinho_e_para_no_drop() {
        let dir = temp_root("watch");
        let h = Arc::new(IndexHandle::new(&dir));
        h.refresh();
        let watcher = h.start_watch(20);
        std::fs::write(dir.join("src/c.rs"), "pub fn delta() {}\n").unwrap();
        let mut visto = false;
        for _ in 0..100 {
            if h.generation() >= 2 && h.stats().symbols == 2 {
                visto = true;
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(
            visto,
            "o vigia deveria ter atualizado o indice (gen {})",
            h.generation()
        );
        drop(watcher);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn vigia_escolhe_o_motor_nativo_quando_disponivel() {
        let dir = temp_root("engine");
        let h = Arc::new(IndexHandle::new(&dir));
        let watcher = h.start_watch(20);
        // O contrato e o mesmo para os dois motores; o motor e observavel.
        assert!(
            watcher.engine() == crate::watch::Engine::Native
                || watcher.engine() == crate::watch::Engine::Polling
        );
        #[cfg(any(target_os = "windows", target_os = "macos", target_os = "linux"))]
        assert!(
            watcher.is_native(),
            "nestas plataformas o motor nativo deve subir"
        );
        drop(watcher);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn grafo_e_reaproveitado_e_refeito_quando_o_indice_muda() {
        let dir = temp_root("graph");
        std::fs::write(
            dir.join("src/a.rs"),
            "pub fn alvo() {}\npub fn usa() { alvo(); }\n",
        )
        .unwrap();
        let h = IndexHandle::new(&dir);
        h.refresh();

        // O grafo e construido na primeira leitura e responde o papel.
        let antes = h.read_graph(|_idx, g| g.role("alvo"));
        assert_eq!(antes, (0, 1), "uma chamada a alvo: {antes:?}");

        // Ler de novo no mesmo indice (mesma geracao) devolve o mesmo, sem custo extra.
        let g1 = h.read_graph(|idx, _g| idx.stats.refs);
        let g2 = h.read_graph(|idx, _g| idx.stats.refs);
        assert_eq!(g1, g2);

        // Arquivo novo entra depois do `refresh()`: o grafo tem de refletir o novo uso.
        std::fs::write(dir.join("src/b.rs"), "pub fn outro() { alvo(); }\n").unwrap();
        h.refresh();
        let depois = h.read_graph(|_idx, g| g.role("alvo"));
        assert_eq!(depois, (0, 2), "dois sites agora: {depois:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
