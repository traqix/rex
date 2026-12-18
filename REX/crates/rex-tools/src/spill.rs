//! Saida grande nao entra no contexto: vai para `.rex/toolout/` e volta cabeca + cauda.
//!
//! Espelha `tools.py::_save_shell_output` do harness Python (ADR-006).

use std::path::Path;

use rex_core::text::{char_count, head_lines, short_hash, tail_lines};

/// Subpasta de auditoria (dentro do workspace).
pub const TOOLOUT_DIR: &str = ".rex/toolout";
pub const WEBFETCH_DIR: &str = ".rex/webfetch";

/// Resultado do spill: texto curto para o contexto + caminho do arquivo bruto.
#[derive(Debug, Clone)]
pub struct Spill {
    pub preview: String,
    pub path: String,
    pub chars: usize,
    pub spilled: bool,
}

/// Grava `body` em `.rex/toolout/<hash>.txt` e devolve cabeca+cauda.
///
/// Abaixo de `threshold` chars nada e gravado: devolve o proprio corpo.
pub fn spill_output(
    root: &Path,
    body: &str,
    threshold: usize,
    head_lines_n: usize,
    tail_lines_n: usize,
) -> Spill {
    let chars = char_count(body);
    if chars <= threshold {
        return Spill {
            preview: body.to_string(),
            path: String::new(),
            chars,
            spilled: false,
        };
    }
    let name = format!("out-{}.txt", short_hash(body));
    let rel = format!("{TOOLOUT_DIR}/{name}");
    let abs = root.join(TOOLOUT_DIR);
    let _ = std::fs::create_dir_all(&abs);
    let _ = std::fs::write(abs.join(&name), body);

    let head = head_lines(body, head_lines_n);
    let tail = tail_lines(body, tail_lines_n);
    let preview = format!(
        "[saida grande: {chars} chars salvos em {rel}]\n--- cabeca ({head_lines_n} linhas) ---\n{head}\n\
         --- cauda ({tail_lines_n} linhas) ---\n{tail}\n[leia o resto com read_file em {rel}]"
    );
    Spill {
        preview,
        path: rel,
        chars,
        spilled: true,
    }
}

/// Grava o HTML bruto de uma pagina (auditoria) e devolve o caminho relativo.
pub fn spill_web_raw(root: &Path, url: &str, html: &str) -> String {
    let name = format!("{}.html", short_hash(url));
    let rel = format!("{WEBFETCH_DIR}/{name}");
    let abs = root.join(WEBFETCH_DIR);
    let _ = std::fs::create_dir_all(&abs);
    let _ = std::fs::write(abs.join(&name), html);
    rel
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn abaixo_do_limite_nao_grava_nada() {
        let dir = std::env::temp_dir().join("rex-spill-a");
        let _ = std::fs::create_dir_all(&dir);
        let s = spill_output(&dir, "curto", 2_000, 8, 25);
        assert!(!s.spilled);
        assert_eq!(s.preview, "curto");
        assert!(s.path.is_empty());
    }

    #[test]
    fn acima_do_limite_grava_e_devolve_cabeca_cauda() {
        let dir = std::env::temp_dir().join("rex-spill-b");
        let _ = std::fs::create_dir_all(&dir);
        let body: String = (0..200).map(|i| format!("linha {i}\n")).collect();
        let s = spill_output(&dir, &body, 100, 3, 4);
        assert!(s.spilled);
        assert!(s.preview.contains("linha 0"), "{}", s.preview);
        assert!(s.preview.contains("linha 199"), "{}", s.preview);
        assert!(!s.preview.contains("linha 100"));
        assert!(dir.join(&s.path).exists(), "arquivo nao criado: {}", s.path);
    }
}
