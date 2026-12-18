//! Validacao de URL antes de qualquer socket (ADR-009).
//!
//! Bloqueia: esquema != http(s), host local/`.local`/`.internal`, IP literal privado,
//! loopback, link-local, CGNAT, multicast, `0.0.0.0`, IPv6 `::1`/`fc00::/7`/`fe80::/10`
//! e IPv4 mapeado em IPv6. Opt-in por `allow_private` (intranet).

use std::net::{Ipv4Addr, Ipv6Addr};

use rex_core::{RexError, RexResult};

/// Extrai o host (sem userinfo, sem porta, sem colchetes) de uma URL http(s).
pub fn host_of(url: &str) -> Option<String> {
    let rest = url.split_once("://")?.1;
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let hostport = authority
        .rsplit_once('@')
        .map(|(_, h)| h)
        .unwrap_or(authority);
    if hostport.starts_with('[') {
        let end = hostport.find(']')?;
        return Some(hostport[..=end].to_string());
    }
    let host = hostport
        .rsplit_once(':')
        .map(|(h, _)| h)
        .unwrap_or(hostport);
    if host.is_empty() {
        return None;
    }
    Some(host.to_ascii_lowercase())
}

/// Porta explicita, se houver.
pub fn port_of(url: &str) -> Option<u16> {
    let rest = url.split_once("://")?.1;
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let hostport = authority
        .rsplit_once('@')
        .map(|(_, h)| h)
        .unwrap_or(authority);
    let (_, port) = hostport.rsplit_once(':')?;
    port.parse::<u16>().ok()
}

/// Devolve a URL normalizada (pronta para o fetch) ou o motivo da recusa.
pub fn validate_url(raw: &str, allow_private: bool) -> RexResult<String> {
    let url = raw.trim();
    if url.is_empty() {
        return Err(RexError::Url("url vazia".into()));
    }
    let lower = url.to_ascii_lowercase();
    if !(lower.starts_with("http://") || lower.starts_with("https://")) {
        return Err(RexError::Url(format!("esquema nao permitido: {url}")));
    }
    let host = host_of(url).ok_or_else(|| RexError::Url(format!("host ausente: {url}")))?;
    if !allow_private {
        if let Some(why) = private_reason(&host) {
            return Err(RexError::Url(format!(
                "{why} ({host}) - use REX_ALLOW_PRIVATE_HOSTS=1"
            )));
        }
    }
    Ok(rex_core::keys::normalize_url(url))
}

/// Motivo pelo qual o host e considerado privado (ou `None`).
fn private_reason(host: &str) -> Option<&'static str> {
    let h = host.trim_end_matches('.');
    if h == "localhost" || h.ends_with(".localhost") {
        return Some("host local");
    }
    if h.ends_with(".local") || h.ends_with(".internal") || h.ends_with(".lan") || h == "local" {
        return Some("host de rede local");
    }
    if let Some(rest) = h.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
        if let Ok(ip) = rest.parse::<Ipv6Addr>() {
            return if is_private_v6(&ip) {
                Some("IPv6 privado/loopback")
            } else {
                None
            };
        }
        return Some("IPv6 literal invalido");
    }
    if let Ok(ip) = h.parse::<Ipv4Addr>() {
        return if is_private_v4(&ip) {
            Some("IPv4 privado/loopback")
        } else {
            None
        };
    }
    // Host so com digitos e pontos (ex.: 2130706433, 0177.0.0.1) e tentativa de bypass.
    if h.chars()
        .all(|c| c.is_ascii_digit() || c == '.' || c == 'x')
    {
        return Some("host numerico ambiguo");
    }
    None
}

fn is_private_v4(ip: &Ipv4Addr) -> bool {
    let o = ip.octets();
    let [a, b, ..] = o;
    ip.is_loopback()
        || ip.is_private()
        || ip.is_link_local()
        || ip.is_broadcast()
        || ip.is_multicast()
        || ip.is_unspecified()
        || a == 0
        || (a == 100 && (64..128).contains(&b)) // CGNAT 100.64/10
        || (a == 169 && b == 254) // metadata cloud
        || (a == 192 && b == 0 && o[2] == 0) // 192.0.0.0/24
        || (a == 198 && (b == 18 || b == 19)) // benchmarking
}

fn is_private_v6(ip: &Ipv6Addr) -> bool {
    if ip.is_loopback() || ip.is_unspecified() || ip.is_multicast() {
        return true;
    }
    let seg = ip.segments();
    let unique_local = (seg[0] & 0xfe00) == 0xfc00; // fc00::/7
    let link_local = (seg[0] & 0xffc0) == 0xfe80; // fe80::/10
    let mapped_v4 = seg[0..5] == [0, 0, 0, 0, 0] && seg[5] == 0xffff;
    if mapped_v4 {
        let v4 = Ipv4Addr::new(
            (seg[6] >> 8) as u8,
            seg[6] as u8,
            (seg[7] >> 8) as u8,
            seg[7] as u8,
        );
        return is_private_v4(&v4);
    }
    unique_local || link_local
}

/// Checagem auxiliar usada pelo `rex-llm` (endpoint do modelo): permite https publico.
pub fn is_public_host(host: &str) -> bool {
    private_reason(host).is_none()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bloqueia_loopback_e_privados() {
        for url in [
            "http://127.0.0.1:8765/api",
            "http://localhost/x",
            "http://10.0.0.5/x",
            "http://192.168.0.1/x",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/x",
            "http://printer.local/x",
            "http://0.0.0.0/x",
        ] {
            assert!(validate_url(url, false).is_err(), "deveria bloquear {url}");
        }
    }

    #[test]
    fn aceita_host_publico_e_normaliza() {
        assert_eq!(
            validate_url("HTTPS://Example.COM:443/a#frag", false).unwrap(),
            "https://example.com/a"
        );
        assert!(validate_url("http://8.8.8.8/x", false).is_ok());
    }

    #[test]
    fn recusa_esquema_que_nao_e_http() {
        assert!(validate_url("file:///etc/passwd", true).is_err());
        assert!(validate_url("ftp://example.com/x", true).is_err());
        assert!(validate_url("javascript:alert(1)", true).is_err());
    }

    #[test]
    fn opt_in_libera_privado() {
        assert!(validate_url("http://127.0.0.1:8765/api", true).is_ok());
    }
}
