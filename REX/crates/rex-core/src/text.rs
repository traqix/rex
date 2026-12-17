//! Utilidades de texto (sem dependências): contagem por caractere, truncamento em
//! fronteira UTF-8 válida, cabeça/cauda de linhas e hash curto estável.

/// Número de caracteres (não bytes).
pub fn char_count(s: &str) -> usize {
    s.chars().count()
}

/// Fatia os primeiros `max` caracteres, sempre em fronteira UTF-8 válida.
pub fn truncate_chars(s: &str, max: usize) -> &str {
    if s.chars().count() <= max {
        return s;
    }
    let idx = s.char_indices().nth(max).map(|(i, _)| i).unwrap_or(s.len());
    &s[..idx]
}

pub fn truncate_chars_owned(s: &str, max: usize) -> String {
    truncate_chars(s, max).to_string()
}

/// `n` primeiras linhas.
pub fn head_lines(s: &str, n: usize) -> String {
    s.lines().take(n).collect::<Vec<_>>().join("\n")
}

/// `n` últimas linhas.
pub fn tail_lines(s: &str, n: usize) -> String {
    let all: Vec<&str> = s.lines().collect();
    let start = all.len().saturating_sub(n);
    all[start..].join("\n")
}

/// Normaliza `\r\n` e `\r` para `\n`.
pub fn normalize_newlines(s: &str) -> String {
    s.replace("\r\n", "\n").replace('\r', "\n")
}

/// Junta espaços e quebras de linha em um espaço só e apara as pontas.
pub fn collapse_spaces(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut last_space = true;
    for ch in s.chars() {
        if ch.is_whitespace() {
            if !last_space {
                out.push(' ');
                last_space = true;
            }
        } else {
            out.push(ch);
            last_space = false;
        }
    }
    out.trim_end().to_string()
}

/// Hash curto (16 hex) com dois offsets distintos: estável entre execuções e
/// plataformas, suficiente para nomear arquivos de auditoria (`<hash>.html`).
pub fn short_hash(seed: &str) -> String {
    const OFFSETS: [u64; 2] = [0xcbf2_9ce4_8422_2325, 0x9e37_79b9_7f4a_7c15];
    let mut out = String::with_capacity(16);
    for offset in OFFSETS {
        let mut h = offset;
        for b in seed.as_bytes() {
            h ^= *b as u64;
            h = h.wrapping_mul(0x0000_0100_0000_01b3);
        }
        out.push_str(&format!("{:08x}", (h & 0xffff_ffff) as u32));
    }
    out
}

/// Estimativa grosseira de tokens (~4 chars/token): métrica, não contrato.
pub fn estimate_tokens(s: &str) -> u64 {
    (s.len() as u64).div_ceil(4)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn truncamento_respeita_fronteira_utf8() {
        let s = "ação";
        assert_eq!(truncate_chars(s, 2), "aç");
        assert_eq!(truncate_chars(s, 99), "ação");
    }

    #[test]
    fn hash_e_estavel_e_tem_16_hex() {
        let a = short_hash("https://exemplo.com/page");
        assert_eq!(a, short_hash("https://exemplo.com/page"));
        assert_eq!(a.len(), 16);
        assert_ne!(a, short_hash("https://exemplo.com/page2"));
    }

    #[test]
    fn cabeca_e_cauda_de_linhas() {
        let s = "l1\nl2\nl3\nl4";
        assert_eq!(head_lines(s, 2), "l1\nl2");
        assert_eq!(tail_lines(s, 2), "l3\nl4");
    }
}
