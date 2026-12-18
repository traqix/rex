//! Vigia do indice: motor **nativo** (`notify`) com queda para polling (ADR-019).
//!
//! Por que existe: o vigia por polling de metadados era deterministico e portavel, mas
//! paga `stat` de toda a arvore a cada tique — em repositorio grande isso custa mais que
//! o proprio `refresh()` que ele dispara. O motor nativo recebe os eventos do sistema
//! (ReadDirectoryChangesW no Windows, FSEvents no macOS, inotify no Linux) e so acorda
//! quando o disco mudou.
//!
//! O polling **nao foi removido**: ele e o fallback. Se o sistema negar o registro do vigia
//! (filesystem de rede, container sem inotify, raiz inexistente), `IndexHandle::start_watch`
//! cai para polling sozinho — mesmo contrato (`check() -> bool`), mesma API.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use notify::{Event, RecommendedWatcher, RecursiveMode, Watcher};

use crate::handle::IndexHandle;
use crate::index::SKIP_DIRS;

/// Coalescencia do motor nativo: um burst de escrita vira um unico `refresh()`.
pub const NATIVE_DEBOUNCE_MS: u64 = 120;
/// Intervalo do polling (quando ele e o motor, ou quando o nativo cai para ele).
pub const FALLBACK_POLL_MS: u64 = 500;

/// Qual motor esta atendendo o vigia (a CLI e o painel mostram isso).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Engine {
    Native,
    Polling,
}

impl Engine {
    pub fn as_str(&self) -> &'static str {
        match self {
            Engine::Native => "nativo",
            Engine::Polling => "polling",
        }
    }
}

/// Vigia do indice: um unico tipo para os dois motores.
pub struct IndexWatcher {
    handle: Arc<IndexHandle>,
    stop: Arc<AtomicBool>,
    /// Ultima geracao ja vista por `check()`.
    seen: AtomicU64,
    engine: Engine,
    thread: Mutex<Option<JoinHandle<()>>>,
}

impl IndexWatcher {
    /// Motor **nativo** (`notify`). `None` se o sistema negar o registro do vigia.
    pub fn start_native(handle: Arc<IndexHandle>) -> Option<Arc<Self>> {
        let root = handle.root().to_path_buf();
        let (tx, rx) = channel::<notify::Result<Event>>();
        let mut watcher: RecommendedWatcher = notify::recommended_watcher(move |res| {
            let _ = tx.send(res);
        })
        .ok()?;
        watcher.watch(&root, RecursiveMode::Recursive).ok()?;

        let stop = Arc::new(AtomicBool::new(false));
        let generation = handle.generation();
        let handle_t = Arc::clone(&handle);
        let stop_t = Arc::clone(&stop);
        // O `watcher` vive dentro do thread: enquanto o thread roda, o registro esta de pe;
        // quando o thread sai, o registro cai junto (e a queda vira polling, abaixo).
        let jh = std::thread::Builder::new()
            .name("rex-index-native".into())
            .spawn(move || native_loop(handle_t, root, watcher, rx, stop_t))
            .ok()?;
        Some(Arc::new(Self {
            handle,
            stop,
            seen: AtomicU64::new(generation),
            engine: Engine::Native,
            thread: Mutex::new(Some(jh)),
        }))
    }

    /// Motor de **polling**: `refresh()` a cada `interval_ms` (deterministico, sem dependencia).
    pub fn start_polling(handle: Arc<IndexHandle>, interval_ms: u64) -> Arc<Self> {
        let interval = interval_ms.max(1);
        let stop = Arc::new(AtomicBool::new(false));
        let generation = handle.generation();
        let handle_t = Arc::clone(&handle);
        let stop_t = Arc::clone(&stop);
        let jh = std::thread::Builder::new()
            .name("rex-index-poll".into())
            .spawn(move || poll_loop(handle_t, stop_t, interval))
            .ok();
        Arc::new(Self {
            handle,
            stop,
            seen: AtomicU64::new(generation),
            engine: Engine::Polling,
            thread: Mutex::new(jh),
        })
    }

    pub fn handle(&self) -> &Arc<IndexHandle> {
        &self.handle
    }

    pub fn engine(&self) -> Engine {
        self.engine
    }

    pub fn is_native(&self) -> bool {
        self.engine == Engine::Native
    }

    /// `true` se o indice mudou desde o ultimo `check()`.
    pub fn check(&self) -> bool {
        let g = self.handle.generation();
        let prev = self.seen.swap(g, Ordering::SeqCst);
        g != prev
    }

    /// Pede a parada do thread (o `drop` tambem faz isso e espera o thread sair).
    pub fn stop(&self) {
        self.stop.store(true, Ordering::SeqCst);
    }
}

impl Drop for IndexWatcher {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        let jh = self.thread.lock().unwrap_or_else(|e| e.into_inner()).take();
        if let Some(jh) = jh {
            let _ = jh.join();
        }
    }
}

/// Laco do polling: dorme em fatias curtas para o `drop` acordar rapido.
fn poll_loop(handle: Arc<IndexHandle>, stop: Arc<AtomicBool>, interval_ms: u64) {
    let interval = interval_ms.max(1);
    while !stop.load(Ordering::SeqCst) {
        let mut slept = 0u64;
        while slept < interval {
            let step = (interval - slept).min(50);
            std::thread::sleep(Duration::from_millis(step));
            slept += step;
            if stop.load(Ordering::SeqCst) {
                return;
            }
        }
        handle.refresh();
    }
}

/// Laco do motor nativo: espera evento, coalesce o burst, atualiza uma vez.
fn native_loop(
    handle: Arc<IndexHandle>,
    root: PathBuf,
    _watcher: RecommendedWatcher,
    rx: Receiver<notify::Result<Event>>,
    stop: Arc<AtomicBool>,
) {
    let debounce = Duration::from_millis(NATIVE_DEBOUNCE_MS);
    loop {
        if stop.load(Ordering::SeqCst) {
            return;
        }
        let first = match rx.recv_timeout(Duration::from_millis(50)) {
            Ok(ev) => ev,
            Err(RecvTimeoutError::Timeout) => continue,
            Err(RecvTimeoutError::Disconnected) => break,
        };
        let mut relevant = relevant_event(&root, &first);
        let deadline = Instant::now() + debounce;
        while Instant::now() < deadline && !stop.load(Ordering::SeqCst) {
            match rx.recv_timeout(Duration::from_millis(10)) {
                Ok(ev) => relevant |= relevant_event(&root, &ev),
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => break,
            }
        }
        if relevant && !stop.load(Ordering::SeqCst) {
            handle.refresh();
        }
    }
    // O sistema parou de entregar eventos (registro perdido): o indice nao pode ficar
    // estagnado, entao o vigia vira polling em vez de morrer.
    if !stop.load(Ordering::SeqCst) {
        poll_loop(handle, stop, FALLBACK_POLL_MS);
    }
}

/// Um evento interessa quando **algum** dos caminhos nao esta numa pasta ignorada.
/// Erro do sistema (ex.: overflow da fila) conta como relevante: um refresh a mais e
/// mais barato que um arquivo alterado que ninguem percebeu.
fn relevant_event(root: &Path, res: &notify::Result<Event>) -> bool {
    match res {
        Ok(ev) => ev.paths.iter().any(|p| !is_ignored(root, p)),
        Err(_) => true,
    }
}

/// `true` para caminhos que o indice nunca varre (`.git`, `target`, `.rex`, ...).
///
/// A ultima componente e o proprio arquivo/evento: so e ignorada quando ela **e** uma
/// dessas pastas (evento de criacao da pasta), nunca por comecar com ponto.
pub fn is_ignored(root: &Path, path: &Path) -> bool {
    let Some(comps) = rel_components(root, path) else {
        return false;
    };
    if comps.is_empty() {
        return false;
    }
    let last = comps.len() - 1;
    comps.iter().enumerate().any(|(i, name)| {
        if i == last {
            SKIP_DIRS.contains(&name.as_str())
        } else {
            SKIP_DIRS.contains(&name.as_str()) || name.starts_with('.')
        }
    })
}

/// Componentes relativas a raiz. Tolera diferenca de caixa no prefixo (Windows: o
/// `notify` devolve o caminho do sistema, a raiz pode vir do usuario).
fn rel_components(root: &Path, path: &Path) -> Option<Vec<String>> {
    if let Ok(rel) = path.strip_prefix(root) {
        return Some(
            rel.components()
                .map(|c| c.as_os_str().to_string_lossy().to_string())
                .collect(),
        );
    }
    let r = root.to_string_lossy().replace('\\', "/").to_lowercase();
    let p = path.to_string_lossy().replace('\\', "/").to_lowercase();
    let rest = p.strip_prefix(&r)?.trim_start_matches('/').to_string();
    Some(
        rest.split('/')
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string())
            .collect(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_root(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-watch-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("src")).unwrap();
        std::fs::write(dir.join("src/a.rs"), "pub fn alpha() {}\n").unwrap();
        dir
    }

    fn esperar(ate: impl Fn() -> bool, passos: u32) -> bool {
        for _ in 0..passos {
            if ate() {
                return true;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        false
    }

    #[test]
    fn is_ignored_respeita_as_pastas_do_indice() {
        let root = Path::new("/proj");
        assert!(is_ignored(root, Path::new("/proj/target/a.rs")));
        assert!(
            is_ignored(Path::new("C:/p"), Path::new("C:/p/.rex/index.json")),
            "cache do indice"
        );
        assert!(is_ignored(root, Path::new("/proj/node_modules/x/y.js")));
        assert!(is_ignored(root, Path::new("/proj/.git/HEAD")));
        assert!(!is_ignored(root, Path::new("/proj/src/a.rs")));
        assert!(
            !is_ignored(root, Path::new("/proj/.gitignore")),
            "arquivo com ponto nao e pasta"
        );
    }

    #[test]
    fn nativo_sobe_e_reindexa_arquivo_novo() {
        let dir = temp_root("nat");
        let h = Arc::new(IndexHandle::new(&dir));
        h.refresh();
        let Some(w) = IndexWatcher::start_native(Arc::clone(&h)) else {
            panic!("notify deveria funcionar neste sistema");
        };
        assert_eq!(w.engine(), Engine::Native);
        assert!(w.is_native());
        std::fs::write(
            dir.join("src/n.rs"),
            "pub fn nova() {}\npub fn outra() {}\n",
        )
        .unwrap();
        assert!(
            esperar(|| h.stats().symbols == 3, 150),
            "o vigia nativo deveria ter reindexado (simbolos {})",
            h.stats().symbols
        );
        assert!(w.check(), "a geracao mudou: check() avisa");
        drop(w);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn nativo_ignora_pastas_fora_do_indice() {
        let dir = temp_root("ign");
        std::fs::create_dir_all(dir.join("target")).unwrap();
        std::fs::create_dir_all(dir.join(".rex")).unwrap();
        let h = Arc::new(IndexHandle::new(&dir));
        h.refresh();
        let Some(w) = IndexWatcher::start_native(Arc::clone(&h)) else {
            panic!("notify deveria funcionar neste sistema");
        };
        let base = h.generation();
        std::fs::write(dir.join("target/ruido.rs"), "fn x() {}\n").unwrap();
        std::fs::write(dir.join(".rex/ruido.json"), "{}").unwrap();
        std::thread::sleep(Duration::from_millis(400));
        assert_eq!(
            h.generation(),
            base,
            "evento em pasta ignorada nao dispara refresh"
        );
        drop(w);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn burst_de_escritas_vira_uma_atualizacao() {
        let dir = temp_root("burst");
        let h = Arc::new(IndexHandle::new(&dir));
        h.refresh();
        let Some(w) = IndexWatcher::start_native(Arc::clone(&h)) else {
            panic!("notify deveria funcionar neste sistema");
        };
        let base = h.generation();
        for i in 0..20 {
            std::fs::write(dir.join(format!("src/b{i}.rs")), "pub fn b() {}\n").unwrap();
        }
        assert!(
            esperar(|| h.stats().symbols >= 21, 200),
            "todos entraram (simbolos {})",
            h.stats().symbols
        );
        std::thread::sleep(Duration::from_millis(300));
        let refreshes = h.generation() - base;
        assert!(
            (1..=3).contains(&refreshes),
            "20 escritas deveriam coalescer em ate 3 updates, foram {refreshes}"
        );
        drop(w);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn auto_cai_para_polling_sem_raiz_valida() {
        let missing = std::env::temp_dir().join(format!("rex-watch-sem-{}-x", std::process::id()));
        let _ = std::fs::remove_dir_all(&missing);
        let h = Arc::new(IndexHandle::with_cache(&missing, false));
        assert!(
            IndexWatcher::start_native(Arc::clone(&h)).is_none(),
            "raiz inexistente: nativo recusa"
        );
        let w = IndexWatcher::start_polling(Arc::clone(&h), 20);
        assert_eq!(w.engine(), Engine::Polling);
        assert!(!w.is_native());
        assert!(w.handle().root() == missing.as_path());
        drop(w);
    }

    #[test]
    fn polling_ainda_atualiza_e_check_avisa() {
        let dir = temp_root("poll");
        let h = Arc::new(IndexHandle::new(&dir));
        h.refresh();
        let w = IndexWatcher::start_polling(Arc::clone(&h), 20);
        assert!(!w.check(), "nada mudou ainda");
        std::fs::write(dir.join("src/p.rs"), "pub fn p() {}\n").unwrap();
        assert!(esperar(|| h.stats().symbols == 2, 100), "polling reindexou");
        assert!(w.check(), "check() reporta a mudanca");
        assert!(!w.check(), "e so uma vez");
        drop(w);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
