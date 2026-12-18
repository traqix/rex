//! Cache em disco do indice (`.rex/index.json`) — ADR-018.
//!
//! A validade de cada entrada e provada por **metadados** (`mtime` + tamanho): o arquivo
//! so e relido e re-parseado quando um dos dois muda. E o mesmo criterio do cache de
//! ferramenta (ADR-016): prova barata, sem confiar no relogio para mais do que
//! "mudou desde a ultima vez".

use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use serde::{Deserialize, Serialize};

use crate::refs::FileRef;
use crate::symbols::Symbol;

/// Diretorio do cache dentro do workspace (ja entra em `SKIP_DIRS` do indice).
pub const CACHE_DIR: &str = ".rex";
pub const CACHE_FILE: &str = "index.json";
/// Formato do arquivo. Incrementar invalida caches antigos.
/// v2: cada entrada passou a guardar tambem as referencias (ADR-020).
/// v3: cada entrada guarda se os simbolos vieram de AST real (ADR-022).
/// v4: referencias de Rust/Python saem do AST (ADR-024).
/// v5: JS/TS passa a ter AST (ADR-032) — o que o lexico gravou antes nao
/// serve mais (simbolos e referencias mudam de forma).
/// v6: Go e Java passam a ter AST (ADR-033).
pub const CACHE_VERSION: u32 = 6;

/// Uma entrada do cache: o que foi extraido de um arquivo-fonte na ultima varredura.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CachedFile {
    pub path: String,
    pub mtime_ms: u64,
    pub size: u64,
    pub lines: u32,
    pub symbols: Vec<Symbol>,
    /// Referencias extraidas no mesmo passe do parsing (ADR-020).
    #[serde(default)]
    pub refs: Vec<FileRef>,
    /// `true` quando os simbolos vieram de um AST real (ADR-022), nao do lexico.
    #[serde(default)]
    pub ast: bool,
}

/// O cache inteiro: so um invalido por versao ou por raiz diferente.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct IndexCache {
    #[serde(default)]
    pub version: u32,
    #[serde(default)]
    pub root: String,
    #[serde(default)]
    pub files: Vec<CachedFile>,
}

impl IndexCache {
    /// Caminho do cache para uma raiz: `<raiz>/.rex/index.json`.
    pub fn path_of(root: &Path) -> PathBuf {
        root.join(CACHE_DIR).join(CACHE_FILE)
    }

    /// Le o cache do disco. `None` se ausente, ilegivel, de outra versao ou de outra raiz.
    pub fn load(root: &Path) -> Option<Self> {
        let raw = std::fs::read_to_string(Self::path_of(root)).ok()?;
        let cache: IndexCache = serde_json::from_str(&raw).ok()?;
        if cache.version != CACHE_VERSION {
            return None;
        }
        if cache.root != root_key(root) {
            return None;
        }
        Some(cache)
    }

    /// Grava o cache. Falha de escrita nunca derruba o turno (cache e otimizacao).
    pub fn save(&self, root: &Path) -> std::io::Result<()> {
        let path = Self::path_of(root);
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir)?;
        }
        let raw = serde_json::to_string(self).map_err(std::io::Error::other)?;
        std::fs::write(&path, raw)
    }

    /// Uma entrada **valida** para o arquivo: mesmo caminho, mesmo `mtime` e mesmo tamanho.
    pub fn lookup(&self, path: &str, mtime_ms: u64, size: u64) -> Option<&CachedFile> {
        self.files
            .iter()
            .find(|f| f.path == path && f.mtime_ms == mtime_ms && f.size == size)
    }

    /// `true` quando o cache tem entradas (senao vale mais varrer do zero).
    pub fn is_empty(&self) -> bool {
        self.files.is_empty()
    }
}

/// `mtime` em milissegundos desde a epoch (0 quando o sistema nao informa).
pub fn mtime_ms(meta: &std::fs::Metadata) -> u64 {
    meta.modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Identidade da raiz gravada no cache (caminho canonico quando possivel).
pub fn root_key(root: &Path) -> String {
    std::fs::canonicalize(root)
        .unwrap_or_else(|_| root.to_path_buf())
        .to_string_lossy()
        .replace('\\', "/")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-cache-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn grava_e_le_de_volta() {
        let dir = temp_dir("roundtrip");
        let cache = IndexCache {
            version: CACHE_VERSION,
            root: root_key(&dir),
            files: vec![CachedFile {
                path: "src/a.rs".into(),
                mtime_ms: 7,
                size: 12,
                lines: 1,
                symbols: vec![],
                refs: vec![],
                ast: false,
            }],
        };
        cache.save(&dir).unwrap();
        let back = IndexCache::load(&dir).expect("cache volta");
        assert_eq!(back.files.len(), 1);
        assert_eq!(back.files[0].path, "src/a.rs");
        assert_eq!(back.files[0].mtime_ms, 7);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn versao_antiga_e_descartada() {
        let dir = temp_dir("versao");
        let mut cache = IndexCache {
            version: CACHE_VERSION - 1,
            root: root_key(&dir),
            files: vec![],
        };
        cache.save(&dir).unwrap();
        assert!(IndexCache::load(&dir).is_none());
        cache.version = CACHE_VERSION;
        cache.save(&dir).unwrap();
        assert!(IndexCache::load(&dir).is_some());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn cache_de_outra_raiz_e_descartado() {
        let dir = temp_dir("raiz");
        let cache = IndexCache {
            version: CACHE_VERSION,
            root: "C:/outro/lugar".into(),
            files: vec![],
        };
        cache.save(&dir).unwrap();
        assert!(IndexCache::load(&dir).is_none());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn lookup_exige_mtime_e_tamanho() {
        let cache = IndexCache {
            version: CACHE_VERSION,
            root: "x".into(),
            files: vec![CachedFile {
                path: "a.rs".into(),
                mtime_ms: 100,
                size: 10,
                lines: 1,
                symbols: vec![],
                refs: vec![],
                ast: false,
            }],
        };
        assert!(cache.lookup("a.rs", 100, 10).is_some());
        assert!(
            cache.lookup("a.rs", 101, 10).is_none(),
            "mtime diferente invalida"
        );
        assert!(
            cache.lookup("a.rs", 100, 11).is_none(),
            "tamanho diferente invalida"
        );
        assert!(cache.lookup("b.rs", 100, 10).is_none());
    }
}
