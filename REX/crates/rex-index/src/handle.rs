//! `IndexHandle`: o indice **vivo** de um workspace (ADR-018).
//!
//! Um handle guarda o ultimo indice construido e so volta ao disco para o que mudou:
//! `refresh()` faz o stat da arvore (barato) e re-parseia apenas os arquivos cujo
//! `mtime` ou tamanho mudou. Sem dependencia de plataforma: o "watch" e polling de
//! metadados, deterministico em teste e igual em Windows e macOS.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use crate::cache::IndexCache;
use crate::index::{BuildStats, Delta, Index};

struct State {
    index: Index,
    cache: IndexCache,
    generation: u64,
    last: Delta,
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
        let cache = if cache_on { IndexCache::load(&root).unwrap_or_default() } else { IndexCache::default() };
        Self {
            root,
            cache_on,
            state: Mutex::new(State {
                index: Index::default(),
                cache,
                generation: 0,
                last: Delta::default(),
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

    /// Liga o vigia de metadados: um thread chama `refresh()` a cada `interval_ms`.
    /// O thread morre junto com o ultimo `Arc<IndexWatcher>`.
    pub fn start_watch(self: &Arc<Self>, interval_ms: u64) -> Arc<IndexWatcher> {
        IndexWatcher::start(Arc::clone(self), interval_ms)
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        // Um panic em outro thread nao pode envenenar o indice: recupera o estado.
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// Vigia por polling de metadados (sem `notify`: zero dependencia de plataforma).
pub struct IndexWatcher {
    handle: Arc<IndexHandle>,
    stop: Arc<AtomicBool>,
    /// Ultima geracao ja vista por `check()` (a CLI usa para imprimir o delta).
    seen: std::sync::atomic::AtomicU64,
}

impl IndexWatcher {
    pub fn start(handle: Arc<IndexHandle>, interval_ms: u64) -> Arc<Self> {
        let interval = interval_ms.max(1);
        let watcher = Arc::new(Self {
            handle,
            stop: Arc::new(AtomicBool::new(false)),
            seen: std::sync::atomic::AtomicU64::new(0),
        });
        let weak = Arc::downgrade(&watcher);
        let stop = Arc::clone(&watcher.stop);
        let handle = Arc::clone(&watcher.handle);
        let _ = std::thread::Builder::new()
            .name("rex-index-watch".into())
            .spawn(move || {
                while !stop.load(Ordering::SeqCst) {
                    // Dorme em fatias de 50ms: o `drop` do watcher acorda o thread rapido.
                    let mut slept = 0u64;
                    while slept < interval {
                        let step = (interval - slept).min(50);
                        std::thread::sleep(Duration::from_millis(step));
                        slept += step;
                        if stop.load(Ordering::SeqCst) {
                            return;
                        }
                    }
                    if weak.upgrade().is_none() {
                        return;
                    }
                    handle.refresh();
                }
            });
        watcher
    }

    pub fn handle(&self) -> &Arc<IndexHandle> {
        &self.handle
    }

    /// `true` se o indice mudou desde o ultimo `check()` (a CLI espera por isso).
    pub fn check(&self) -> bool {
        let g = self.handle.generation();
        let prev = self.seen.swap(g, Ordering::SeqCst);
        g != prev
    }
}

impl Drop for IndexWatcher {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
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
        std::fs::write(dir.join("src/b.rs"), "pub fn beta() {}\npub fn gamma() {}\n").unwrap();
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
            assert!(IndexCache::path_of(&dir).exists(), "cache gravado em .rex/index.json");
        }
        let h2 = IndexHandle::new(&dir);
        let d = h2.refresh();
        assert_eq!(d.parsed, 0, "sessao nova reaproveita o cache: {d:?}");
        assert!(d.reused >= 1, "{d:?}");
        assert_eq!(h2.stats().symbols, 1, "os simbolos vem do cache, nao do arquivo");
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
        assert!(!IndexCache::path_of(&dir).exists(), "nao grava com cache off");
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
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(visto, "o vigia deveria ter atualizado o indice (gen {})", h.generation());
        drop(watcher);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
