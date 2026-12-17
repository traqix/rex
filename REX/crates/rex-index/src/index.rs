use std::path::{Path, PathBuf};

use rex_core::{RexError, RexResult};

use crate::symbols::{extract_symbols, is_source_file, Lang, Symbol};

/// Diretorios que nunca entram no indice.
const SKIP_DIRS: [&str; 9] = [".git", "target", "node_modules", ".rex", ".venv", "venv", "dist", "build", ".probe"];
const MAX_FILES: usize = 4_000;
const MAX_FILE_BYTES: usize = 2_000_000;

#[derive(Debug, Clone, Default, serde::Serialize)]
pub struct BuildStats {
    pub files: usize,
    pub source_files: usize,
    pub symbols: usize,
    pub bytes: usize,
}

#[derive(Debug, Clone)]
pub struct IndexedFile {
    pub path: String,
    pub lang: Lang,
    pub lines: u32,
    pub symbols: Vec<Symbol>,
}

#[derive(Debug, Clone, Default)]
pub struct Index {
    pub root: PathBuf,
    pub files: Vec<IndexedFile>,
    pub stats: BuildStats,
}

impl Index {
    /// Varre a raiz (sem seguir links simbolicos) e extrai simbolos dos arquivos-fonte.
    pub fn build(root: impl AsRef<Path>) -> RexResult<Self> {
        let root = root.as_ref().to_path_buf();
        let mut idx = Index { root: root.clone(), ..Default::default() };
        let mut stack = vec![root.clone()];
        while let Some(dir) = stack.pop() {
            let entries = match std::fs::read_dir(&dir) {
                Ok(e) => e,
                Err(_) => continue,
            };
            for entry in entries.flatten() {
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
                if !is_source || meta.len() as usize > MAX_FILE_BYTES {
                    if is_source {
                        idx.stats.source_files += 1;
                    }
                    continue;
                }
                let content = match std::fs::read_to_string(&path) {
                    Ok(c) => c,
                    Err(_) => continue,
                };
                let lines = content.lines().count() as u32;
                let symbols = extract_symbols(&rel, &content);
                idx.stats.source_files += 1;
                idx.stats.symbols += symbols.len();
                idx.stats.bytes += content.len();
                let lang = Lang::from_path(&rel);
                idx.files.push(IndexedFile { path: rel, lang, lines, symbols });
            }
        }
        idx.files.sort_by(|a, b| a.path.cmp(&b.path));
        Ok(idx)
    }

    pub fn file(&self, path: &str) -> Option<&IndexedFile> {
        let want = path.replace('\\', "/").trim_start_matches("./").to_string();
        self.files.iter().find(|f| f.path == want)
    }

    /// Todos os simbolos, com o caminho junto.
    pub fn symbols(&self) -> impl Iterator<Item = (&str, &Symbol)> {
        self.files.iter().flat_map(|f| f.symbols.iter().map(move |s| (f.path.as_str(), s)))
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
        std::fs::write(dir.join("src/lib.rs"), "pub fn alpha() {}\npub fn beta() {}\n").unwrap();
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
}
