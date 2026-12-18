//! Resposta estrutural do indice para o stub da compactacao (F7.19, ADR-036).
//!
//! A compactacao pergunta "quais simbolos existem nas linhas 10-40 de `src/x.rs`?"
//! e o stub passa a carregar isso. A consulta e **pura** (so o indice em memoria):
//! quem chama decide se precisa antes de atualizar o indice (`IndexHandle::refresh`).

use rex_core::structure::{QueryAnswer, QueryKey, StructSym};

use crate::index::Index;

/// Teto de simbolos por consulta (o stub mostra menos: `summary::MAX_STRUCT`).
pub const MAX_ANSWER_SYMBOLS: usize = 24;

/// Simbolos do indice que **intersectam** a faixa pedida.
///
/// Devolve `QueryAnswer::default()` (`total_lines == 0`) quando o arquivo nao esta no
/// indice - o stub entao nao ganha linha estrutural nenhuma.
pub fn answer(index: &Index, key: &QueryKey) -> QueryAnswer {
    let Some(file) = index.file(&key.path) else {
        return QueryAnswer::default();
    };
    let to = key.to.unwrap_or(file.lines).max(key.from);
    let symbols: Vec<StructSym> = file
        .symbols
        .iter()
        .filter(|s| s.end_line >= key.from && s.line <= to)
        .take(MAX_ANSWER_SYMBOLS)
        .map(|s| StructSym {
            name: s.name.clone(),
            kind: s.kind.as_str().to_string(),
            line: s.line,
            end_line: s.end_line,
            clipped: s.line < key.from || s.end_line > to,
        })
        .collect();
    QueryAnswer { symbols, total_lines: file.lines, lang: file.lang.as_str().to_string() }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_root(nome: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("rex_struct_{nome}_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("src")).unwrap();
        dir
    }

    const FONTE: &str = "\
pub fn primeiro() {
    let a = 1;
}

pub struct Caixa {
    pub n: u32,
}

pub fn ultimo() {
    let b = 2;
}
";

    #[test]
    fn simbolos_que_intersectam_a_faixa() {
        let dir = temp_root("faixa");
        std::fs::write(dir.join("src/x.rs"), FONTE).unwrap();
        let idx = Index::build(&dir).unwrap();

        // Arquivo inteiro: os tres simbolos, com o tipo de cada um.
        let todo = answer(&idx, &QueryKey { path: "src/x.rs".into(), from: 1, to: None });
        assert_eq!(todo.total_lines, 11, "{todo:?}");
        assert_eq!(todo.lang, "rust");
        let nomes: Vec<&str> = todo.symbols.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(nomes, vec!["primeiro", "Caixa", "ultimo"], "{todo:?}");
        assert_eq!(todo.symbols[1].kind, "struct", "{todo:?}");

        // So a primeira funcao (linhas 1-3): o resto nao entra.
        let so = answer(&idx, &QueryKey { path: "src/x.rs".into(), from: 1, to: Some(3) });
        assert_eq!(so.symbols.len(), 1, "{so:?}");
        assert_eq!(so.symbols[0].name, "primeiro");
        assert_eq!((so.symbols[0].line, so.symbols[0].end_line), (1, 3));

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn arquivo_fora_do_indice_nao_responde() {
        let dir = temp_root("fora");
        std::fs::write(dir.join("src/x.rs"), FONTE).unwrap();
        let idx = Index::build(&dir).unwrap();
        let vazio = answer(&idx, &QueryKey { path: "src/nao_existe.rs".into(), from: 1, to: None });
        assert_eq!(vazio, QueryAnswer::default());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
