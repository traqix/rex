//! Deteccao de codificacao: BOM > `Content-Type` > `<meta charset>` > UTF-8 > latin1.

use encoding_rs::{Encoding, UTF_8, WINDOWS_1252};

/// Decodifica o corpo HTTP com a melhor evidencia disponivel.
pub fn decode(body: &[u8], content_type: &str) -> String {
    if let Some((enc, bom_len)) = encoding_rs::Encoding::for_bom(body) {
        let (text, _) = enc.decode_without_bom_handling(&body[bom_len..]);
        return text.into_owned();
    }
    if let Some(label) = charset_from_content_type(content_type) {
        if let Some(enc) = Encoding::for_label(label.as_bytes()) {
            let (text, _) = enc.decode_without_bom_handling(body);
            return text.into_owned();
        }
    }
    if let Some(label) = charset_from_meta(body) {
        if let Some(enc) = Encoding::for_label(label.as_bytes()) {
            let (text, _) = enc.decode_without_bom_handling(body);
            return text.into_owned();
        }
    }
    let (text, had_errors) = UTF_8.decode_without_bom_handling(body);
    if !had_errors {
        return text.into_owned();
    }
    let (text, _) = WINDOWS_1252.decode_without_bom_handling(body);
    text.into_owned()
}

pub fn charset_from_content_type(content_type: &str) -> Option<String> {
    let lower = content_type.to_ascii_lowercase();
    let idx = lower.find("charset=")?;
    let rest = &content_type[idx + 8..];
    let label: String = rest
        .chars()
        .skip_while(|c| *c == ' ' || *c == '"' || *c == '\'')
        .take_while(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .collect();
    if label.is_empty() {
        None
    } else {
        Some(label)
    }
}

/// Procura `<meta charset="x">` ou `<meta http-equiv content="...charset=x">`
/// nos primeiros 4KB (spec: a declaracao mora no topo).
pub fn charset_from_meta(body: &[u8]) -> Option<String> {
    let head_len = body.len().min(4_096);
    let head = String::from_utf8_lossy(&body[..head_len]).to_ascii_lowercase();
    let idx = head.find("charset")?;
    let rest = &head[idx..];
    let eq = rest.find('=')?;
    let label: String = rest[eq + 1..]
        .chars()
        .skip_while(|c| *c == ' ' || *c == '"' || *c == '\'')
        .take_while(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .collect();
    if label.is_empty() {
        None
    } else {
        Some(label)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn le_charset_do_content_type() {
        assert_eq!(
            charset_from_content_type("text/html; charset=ISO-8859-1").as_deref(),
            Some("ISO-8859-1")
        );
        assert_eq!(
            charset_from_content_type("text/html; charset=\"utf-8\"").as_deref(),
            Some("utf-8")
        );
        assert_eq!(charset_from_content_type("text/html"), None);
    }

    #[test]
    fn iso8859_1_decodifica_acentos() {
        let body = b"<p>a\xe7\xe3o</p>";
        let text = decode(body, "text/html; charset=ISO-8859-1");
        assert!(text.contains("ação"), "{text}");
    }

    #[test]
    fn meta_charset_e_usado_sem_header() {
        let body =
            b"<html><head><meta charset=\"iso-8859-1\"></head><body>a\xe7\xe3o</body></html>";
        let text = decode(body, "text/html");
        assert!(text.contains("ação"), "{text}");
    }

    #[test]
    fn utf8_com_bom_e_respeitado() {
        let mut body = vec![0xEF, 0xBB, 0xBF];
        body.extend_from_slice("açúcar".as_bytes());
        let text = decode(&body, "text/plain");
        assert_eq!(text, "açúcar");
    }
}
