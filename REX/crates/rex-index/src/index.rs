use std::collections::BTreeSet;
use std::path::{Path, PathBuf};

use rex_core::{RexError, RexResult};

use crate::cache::{self, CachedFile, IndexCache, CACHE_VERSION};
use crate::refs::{extract_refs, FileRef};
use crate::symbols::{extract_symbols_ex, is_source_file, Lang, Symbol};

/// Diretorios que nunca entram no indice.
pub const SKIP_DIRS: [&str; 9] = [
    ".git",
    "target",
    "node_modules",
    ".rex",
    ".venv",
    "venv",
    "dist",
    "build",
    ".probe",
];
const MAX_FILES: usize = 4_000;
const MAX_FILE_BYTES: usize = 2_000_000;

#[derive(Debug, Clone, Default, serde::Serialize)]
pub struct BuildStats {
    pub files: usize,
    pub source_files: usize,
    pub symbols: usize,
    pub bytes: usize,
    /// Referencias (chamadas/acessos qualificados) conhecidas pelo indice (ADR-020).
    pub refs: usize,
    /// Arquivos-fonte cujos simbolos vieram de um AST real (ADR-022).
    pub ast_files: usize,
}

/// O que mudou entre duas varreduras (ADR-018).
#[derive(Debug, Clone, Default, PartialEq, Eq, serde::Serialize)]
pub struct Delta {
    /// Arquivos vistos na varredura.
    pub scanned: usize,
    /// Arquivos-fonte lidos e re-parseados (metadados mudaram ou nao havia cache).
    pub parsed: usize,
    /// Arquivos-fonte que vieram do cache (mtime + tamanho iguais).
    pub reused: usize,
    /// Entradas do cache que sumiram da arvore.
    pub removed: usize,
}

impl Delta {
    /// `true` quando nada mudou: o indice nao precisa ser regravado em disco.
    pub fn is_fresh(&self) -> bool {
        self.parsed == 0 && self.removed == 0
    }
}

#[derive(Debug, Clone, serde::Serialize)]
pub struct IndexedFile {
    pub path: String,
    pub lang: Lang,
    pub lines: u32,
    pub symbols: Vec<Symbol>,
    /// Referencias do arquivo (ADR-020): extraidas no mesmo passe do parsing.
    pub refs: Vec<FileRef>,
    /// `true` quando os simbolos vieram de um AST real (ADR-022), nao do lexico.
    #[serde(default)]
    pub ast: bool,
}

#[derive(Debug, Clone, Default, serde::Serialize)]
pub struct Index {
    pub root: PathBuf,
    pub files: Vec<IndexedFile>,
    pub stats: BuildStats,
}

impl Index {
    /// Varre a raiz (sem seguir links simbolicos) e extrai simbolos dos arquivos-fonte.
    pub fn build(root: impl AsRef<Path>) -> RexResult<Self> {
        Ok(Self::build_with_cache(root, None).0)
    }

    /// Varre a raiz reaproveitando o que os **metadados** provam inalterado.
    ///
    /// Nao e preciso confiar no relogio para mais do que "mudou desde a ultima vez":
    /// uma entrada so vale com o mesmo `mtime` **e** o mesmo tamanho. Arquivos que
    /// passam na prova nao sao abertos nem re-parseados (o custo vira `stat`).
    ///
    /// Devolve `(indice, delta, cache_novo)` — o cache novo deve ser gravado por quem
    /// chamou (so quando `!delta.is_fresh()`).
    pub fn build_with_cache(
        root: impl AsRef<Path>,
        prev: Option<&IndexCache>,
    ) -> (Self, Delta, IndexCache) {
        let root = root.as_ref().to_path_buf();
        let mut idx = Index {
            root: root.clone(),
            ..Default::default()
        };
        let mut delta = Delta::default();
        let mut entries: Vec<CachedFile> = Vec::new();
        let mut seen: BTreeSet<String> = BTreeSet::new();
        let mut stack = vec![root.clone()];
        while let Some(dir) = stack.pop() {
            let entries_in_dir = match std::fs::read_dir(&dir) {
                Ok(e) => e,
                Err(_) => continue,
            };
            for entry in entries_in_dir.flatten() {
                let path = entry.path();
                let name = entry.file_name().to_string_lossy().to_string();
                let meta = match entry.metadata() {
                    Ok(m) => m,
                    Err(_) => continue,
                };
                if meta.is_dir() {
                    if !SKIP_DIRS.contains(&name.as_str()) && !name.starts_with('.') {
                        stack.push(path);
                    }
                    continue;
                }
                if !meta.is_file() || idx.files.len() >= MAX_FILES {
                    continue;
                }
                let rel = path
                    .strip_prefix(&root)
                    .unwrap_or(&path)
                    .to_string_lossy()
                    .replace('\\', "/");
                let is_source = is_source_file(&rel);
                idx.stats.files += 1;
                delta.scanned += 1;
                if !is_source || meta.len() as usize > MAX_FILE_BYTES {
                    if is_source {
                        idx.stats.source_files += 1;
                    }
                    continue;
                }

                let mtime = cache::mtime_ms(&meta);
                let size = meta.len();
                let lang = Lang::from_path(&rel);
                seen.insert(rel.clone());

                // Prova barata: mesmo mtime e mesmo tamanho = mesmo conteudo.
                if let Some(hit) = prev.and_then(|c| c.lookup(&rel, mtime, size)) {
                    idx.stats.source_files += 1;
                    idx.stats.symbols += hit.symbols.len();
                    idx.stats.refs += hit.refs.len();
                    idx.stats.bytes += size as usize;
                    if hit.ast {
                        idx.stats.ast_files += 1;
                    }
                    idx.files.push(IndexedFile {
                        path: rel,
                        lang,
                        lines: hit.lines,
                        symbols: hit.symbols.clone(),
                        refs: hit.refs.clone(),
                        ast: hit.ast,
                    });
                    entries.push(hit.clone());
                    delta.reused += 1;
                    continue;
                }

                let content = match std::fs::read_to_string(&path) {
                    Ok(c) => c,
                    Err(_) => {
                        seen.remove(&rel);
                        continue;
                    }
                };
                let lines = content.lines().count() as u32;
                let (symbols, ast) = extract_symbols_ex(&rel, &content);
                // Referencias no mesmo passe: o arquivo ja esta em memoria (ADR-020).
                let refs = extract_refs(&rel, &content);
                idx.stats.source_files += 1;
                idx.stats.symbols += symbols.len();
                idx.stats.refs += refs.len();
                idx.stats.bytes += content.len();
                if ast {
                    idx.stats.ast_files += 1;
                }
                delta.parsed += 1;
                entries.push(CachedFile {
                    path: rel.clone(),
                    mtime_ms: mtime,
                    size,
                    lines,
                    symbols: symbols.clone(),
                    refs: refs.clone(),
                    ast,
                });
                idx.files.push(IndexedFile {
                    path: rel,
                    lang,
                    lines,
                    symbols,
                    refs,
                    ast,
                });
            }
        }
        idx.files.sort_by(|a, b| a.path.cmp(&b.path));
        entries.sort_by(|a, b| a.path.cmp(&b.path));
        delta.removed = match prev {
            Some(c) => c.files.iter().filter(|f| !seen.contains(&f.path)).count(),
            None => 0,
        };
        let next = IndexCache {
            version: CACHE_VERSION,
            root: cache::root_key(&root),
            files: entries,
        };
        (idx, delta, next)
    }

    pub fn file(&self, path: &str) -> Option<&IndexedFile> {
        let want = path.replace('\\', "/").trim_start_matches("./").to_string();
        self.files.iter().find(|f| f.path == want)
    }

    /// Todos os simbolos, com o caminho junto.
    pub fn symbols(&self) -> impl Iterator<Item = (&str, &Symbol)> {
        self.files
            .iter()
            .flat_map(|f| f.symbols.iter().map(move |s| (f.path.as_str(), s)))
    }

    /// Busca por nome de simbolo (case-insensitive), com teto de resultados.
    pub fn find_symbols(&self, needle: &str, max: usize) -> Vec<(&str, &Symbol)> {
        let needle = needle.to_lowercase();
        let mut out = Vec::new();
        for (path, sym) in self.symbols() {
            if sym.name.to_lowercase().contains(&needle) {
                out.push((path, sym));
                if out.len() >= max {
                    break;
                }
            }
        }
        out
    }
}

// mantem RexError utilizado mesmo quando a funcao nao erra na leitura
#[allow(dead_code)]
fn _err(m: &str) -> RexError {
    RexError::Config(m.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn indexa_um_projeto_temporario() {
        let dir = std::env::temp_dir().join(format!("rex-idx-{}", rex_core::text::short_hash("t")));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("src")).unwrap();
        std::fs::write(
            dir.join("src/lib.rs"),
            "pub fn alpha() {}\npub fn beta() {}\n",
        )
        .unwrap();
        std::fs::write(dir.join("notas.txt"), "texto").unwrap();
        std::fs::create_dir_all(dir.join("target")).unwrap();
        std::fs::write(dir.join("target/skip.rs"), "fn ignorada() {}").unwrap();

        let idx = Index::build(&dir).unwrap();
        assert_eq!(idx.stats.source_files, 1);
        assert_eq!(idx.stats.symbols, 2);
        assert!(idx.file("src/lib.rs").is_some());
        assert!(idx.file("target/skip.rs").is_none());
        assert_eq!(idx.find_symbols("alph", 5).len(), 1);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn segunda_varredura_reaproveita_o_cache() {
        let dir = std::env::temp_dir().join(format!("rex-idx-delta-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("src")).unwrap();
        std::fs::write(dir.join("src/a.rs"), "pub fn alpha() {}\n").unwrap();

        let (_, d1, cache) = Index::build_with_cache(&dir, None);
        assert_eq!(d1.parsed, 1, "{d1:?}");
        assert_eq!(d1.reused, 0);
        let (idx, d2, _) = Index::build_with_cache(&dir, Some(&cache));
        assert_eq!(d2.parsed, 0, "nada mudou: {d2:?}");
        assert_eq!(d2.reused, 1);
        assert_eq!(idx.stats.symbols, 1, "simbolos vem do cache");
        assert!(idx.file("src/a.rs").is_some());

        // Conteudo diferente com o MESMO tamanho: o mtime muda e invalida.
        std::thread::sleep(std::time::Duration::from_millis(20));
        std::fs::write(dir.join("src/a.rs"), "pub fn gamma() {}\n").unwrap();
        let (idx3, d3, _) = Index::build_with_cache(&dir, Some(&cache));
        let nomes: Vec<&str> = idx3
            .file("src/a.rs")
            .unwrap()
            .symbols
            .iter()
            .map(|s| s.name.as_str())
            .collect();
        assert_eq!(d3.parsed, 1, "mtime diferente re-parseia: {d3:?}");
        assert!(nomes.contains(&"gamma") || nomes.contains(&"alpha"));

        // Arquivo removido: sai do indice e conta como `removed`.
        std::fs::remove_file(dir.join("src/a.rs")).unwrap();
        let (idx4, d4, _) = Index::build_with_cache(&dir, Some(&cache));
        assert_eq!(d4.removed, 1, "{d4:?}");
        assert!(idx4.files.is_empty());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
