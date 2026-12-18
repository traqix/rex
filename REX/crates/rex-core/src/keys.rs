//! Chaves normalizadas de documento (usadas pela cobertura e pelo webplan).
///
/// `file:<path>` - minusculas, `/` como separador, sem `./` nem barras duplicadas.
/// `web:<url>`  - sem fragmento, host minusculo, `:80`/`:443` implicitos removidos.

pub fn file_key(path: &str) -> String {
    let mut p = path.replace('\\', "/");
    while p.starts_with("./") {
        p = p[2..].to_string();
    }
    while p.contains("//") {
        p = p.replace("//", "/");
    }
    format!("file:{}", p.trim_start_matches('/').to_lowercase())
}

/// Normalizacao de URL sem dependencias: minusculo no esquema/host, sem fragmento,
/// sem porta implicita, caminho vazio vira `/`.
pub fn normalize_url(raw: &str) -> String {
    let trimmed = raw.trim();
    let no_fragment = trimmed.split('#').next().unwrap_or(trimmed);
    let (scheme, rest) = match no_fragment.find("://") {
        Some(i) => (&no_fragment[..i], &no_fragment[i + 3..]),
        None => return no_fragment.to_string(),
    };
    let (authority, path) = match rest.find('/') {
        Some(i) => (&rest[..i], &rest[i..]),
        None => (rest, "/"),
    };
    let (host_port, userinfo) = match authority.rsplit_once('@') {
        Some((u, h)) => (h, Some(u)),
        None => (authority, None),
    };
    let scheme_lower = scheme.to_lowercase();
    let lower = host_port.to_lowercase();
    let (host, port) = match lower.rsplit_once(':') {
        Some((h, p)) if !p.is_empty() && p.chars().all(|c| c.is_ascii_digit()) => (h, Some(p)),
        _ => (lower.as_str(), None),
    };
    let implicit = matches!(
        (scheme_lower.as_str(), port),
        ("http", Some("80")) | ("https", Some("443"))
    );
    let host_out = if implicit {
        host.to_string()
    } else if let Some(p) = port {
        format!("{host}:{p}")
    } else {
        host.to_string()
    };
    let mut query = String::new();
    let mut clean_path = path.to_string();
    if let Some(i) = clean_path.find('?') {
        query = clean_path[i..].to_string();
        clean_path = clean_path[..i].to_string();
    }
    if clean_path.is_empty() {
        clean_path = "/".to_string();
    }
    let auth = match userinfo {
        Some(u) => format!("{u}@{host_out}"),
        None => host_out,
    };
    format!(
        "{}://{}{}{}",
        scheme.to_lowercase(),
        auth,
        clean_path,
        query
    )
}

pub fn web_key(url: &str) -> String {
    format!("web:{}", normalize_url(url))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_key_normaliza_barras_e_caixa() {
        assert_eq!(
            file_key("./Crates\\Rex-Core\\src\\Lib.rs"),
            "file:crates/rex-core/src/lib.rs"
        );
    }

    #[test]
    fn url_perde_fragmento_e_porta_implicita() {
        assert_eq!(
            normalize_url("HTTPS://Exemplo.COM:443/Page?a=1#topo"),
            "https://exemplo.com/Page?a=1"
        );
        assert_eq!(normalize_url("http://exemplo.com"), "http://exemplo.com/");
        assert_eq!(
            normalize_url("https://exemplo.com:8443/x"),
            "https://exemplo.com:8443/x"
        );
    }

    #[test]
    fn web_key_prefixa() {
        assert_eq!(web_key("https://A.test/x"), "web:https://a.test/x");
    }
}
