//! Resumo deterministico de um resultado de ferramenta compactado (F7.8, ADR-021).
//!
//! Quando a compactacao estiga um resultado, o texto inteiro sai do historico. Aqui a
//! pista que importa **sobrevive**: linhas-ancora (erro de compilador, `arquivo:linha`
//! de busca, `exit=` do shell, primeira linha) + o resumo da chamada (`nome(args)`).
//!
//! Zero LLM: regra lexica, estavel e testavel. O modelo le o resumo, nao o texto.

/// Teto de linhas-ancora preservadas no stub.
pub const MAX_ANCHORS: usize = 6;
/// Teto de chars por linha-ancora.
pub const MAX_ANCHOR_CHARS: usize = 160;
/// Teto de chars do resumo da chamada.
pub const MAX_DIGEST_CHARS: usize = 120;

/// Assinaturas que valem como pista (erro/falha/aviso de ferramenta).
const SIGNATURES: &[&str] = &[
    "error[",
    "error:",
    "error E",
    "error TS",
    "panicked at",
    "FAILED",
    "test result:",
    "Traceback",
    "AssertionError",
    "assertion `",
    "warning:",
    "Exception",
];

/// A linha carrega `arquivo:linha` (saida de busca) ou `--> arquivo:linha:col`?
///
/// Exige `/`, `.` ou `\` a esquerda do `:` — sem isso `12:30` num log viraria ancora.
pub fn has_location(line: &str) -> bool {
    if line.len() > 2_000 {
        return false;
    }
    let cs: Vec<char> = line.chars().collect();
    let mut i = 0;
    while i + 1 < cs.len() {
        if cs[i] == ':' && cs[i + 1].is_ascii_digit() {
            let mut j = i;
            let mut pathish = false;
            while j > 0 && !cs[j - 1].is_whitespace() {
                j -= 1;
                let c = cs[j];
                if c == '/' || c == '.' || c == '\\' {
                    pathish = true;
                }
            }
            let mut k = i + 1;
            while k < cs.len() && cs[k].is_ascii_digit() {
                k += 1;
            }
            let fim = k == cs.len() || cs[k] == ':' || cs[k].is_whitespace();
            if pathish && j < i && k > i + 1 && fim {
                return true;
            }
            i = k.max(i + 1);
            continue;
        }
        i += 1;
    }
    false
}

fn is_signature(line: &str) -> bool {
    SIGNATURES.iter().any(|s| line.contains(s))
}

fn should_keep(line: &str) -> bool {
    is_signature(line)
        || has_location(line)
        || line.starts_with("exit=")
        || line.starts_with("[web_fetch]")
        || line.starts_with("blocos=")
        || line.starts_with("[busca truncada")
        || line.starts_with("[cortado em")
}

/// Corta em `max` chars (sem quebrar char multibyte) e marca o corte.
fn clip(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        return s.to_string();
    }
    let mut out: String = s.chars().take(max.saturating_sub(1)).collect();
    out.push('…');
    out
}

fn one_line(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Linhas-ancora de um resultado, na ordem de prioridade: assinaturas de erro, depois
/// localizacoes `arquivo:linha`, depois o resto que casa, e por fim a primeira linha
/// (identidade do resultado). Sem repeticao, ate `MAX_ANCHORS`.
pub fn anchors(content: &str) -> Vec<String> {
    let mut sig: Vec<String> = Vec::new();
    let mut loc: Vec<String> = Vec::new();
    let mut other: Vec<String> = Vec::new();
    let mut first: Option<String> = None;

    for raw in content.lines() {
        let line = raw.trim();
        if line.is_empty() {
            continue;
        }
        if first.is_none() {
            first = Some(clip(line, MAX_ANCHOR_CHARS));
        }
        if sig.len() >= MAX_ANCHORS && loc.len() >= MAX_ANCHORS {
            break;
        }
        if !should_keep(line) {
            continue;
        }
        let short = clip(line, MAX_ANCHOR_CHARS);
        let bucket = if is_signature(line) {
            &mut sig
        } else if has_location(line) {
            &mut loc
        } else {
            &mut other
        };
        if bucket.len() < MAX_ANCHORS && !bucket.iter().any(|x| x == &short) {
            bucket.push(short);
        }
    }

    let mut out: Vec<String> = Vec::new();
    for bucket in [sig, loc, other] {
        for line in bucket {
            if out.len() >= MAX_ANCHORS {
                break;
            }
            if !out.iter().any(|x| x == &line) {
                out.push(line);
            }
        }
    }
    if let Some(f) = first {
        if out.len() < MAX_ANCHORS && !out.iter().any(|x| x == &f) {
            out.push(f);
        }
    }
    out
}

/// Resumo curto dos argumentos: `(path="src/x.rs", limit=40)`.
///
/// `serde_json::Value` guarda objeto em `BTreeMap` (sem `preserve_order`), entao a
/// ordem das chaves e canonica - dois argumentos iguais dao o mesmo resumo.
pub fn digest(args: &serde_json::Value) -> String {
    let mut parts: Vec<String> = Vec::new();
    if let Some(obj) = args.as_object() {
        for (k, v) in obj {
            let shown = match v {
                serde_json::Value::String(s) => format!("\"{}\"", clip(&one_line(s), 48)),
                other => clip(&one_line(&other.to_string()), 32),
            };
            parts.push(format!("{k}={shown}"));
            if parts.len() >= 4 {
                break;
            }
        }
    }
    clip(&format!("({})", parts.join(", ")), MAX_DIGEST_CHARS)
}

/// O stub que substitui o resultado inteiro no historico.
///
/// Mantem o prefixo `[resultado compactado` (contrato observavel das metricas e dos
/// testes) e carrega o resumo da chamada + as linhas-ancora.
pub fn stub(
    call: Option<(&str, &serde_json::Value)>,
    content_chars: usize,
    anchor_lines: &[String],
) -> String {
    let mut out = format!("[resultado compactado - {content_chars} chars liberados]");
    if let Some((name, args)) = call {
        out.push_str(&format!(" {name}{}", digest(args)));
    }
    out.push('\n');
    if anchor_lines.is_empty() {
        out.push_str("  (sem linha-ancora: resultado sem erro nem localizacao)\n");
    } else {
        for a in anchor_lines {
            out.push_str(&format!("  {a}\n"));
        }
    }
    out.push_str("Chame a mesma ferramenta com os mesmos argumentos se precisar do texto inteiro.");
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ancora_de_erro_de_compilador() {
        let out = "error[E0308]: mismatched types\n  --> crates/rex-core/src/keys.rs:42:9\n";
        let a = anchors(out);
        assert!(a.iter().any(|l| l.contains("error[E0308]")), "{a:?}");
        assert!(a.iter().any(|l| l.contains("keys.rs:42:9")), "{a:?}");
    }

    #[test]
    fn ancora_de_busca_arquivo_linha() {
        let out = "src/main.rs:12: fn main() {\nsrc/main.rs:40: let x = 1;\n--\n";
        let a = anchors(out);
        assert_eq!(a.len(), 2, "{a:?}");
        assert!(a[0].starts_with("src/main.rs:12:"), "{a:?}");
    }

    #[test]
    fn horario_de_log_nao_e_ancora() {
        assert!(!has_location("2024-05-01 12:30:00 INFO start"));
        assert!(!has_location("   42 | fn foo() {}"));
        assert!(has_location("crates/rex-core/src/lib.rs:1: //! doc"));
    }

    #[test]
    fn codigo_fonte_sem_erro_nao_vira_ancora_e_a_primeira_linha_fica() {
        let out = "    1 | use std::path::Path;\n    2 | use serde::Serialize;\n    3 |\n";
        let a = anchors(out);
        assert_eq!(a.len(), 1, "{a:?}");
        assert!(a[0].starts_with("1 | use std::path::Path;"), "{a:?}");
    }

    #[test]
    fn resumo_da_chamada_e_canonico_e_curto() {
        let a = serde_json::json!({"path": "src/main.rs", "limit": 40});
        let b = serde_json::json!({"limit": 40, "path": "src/main.rs"});
        assert_eq!(digest(&a), digest(&b));
        let d = digest(&a);
        assert!(d.contains("path=\"src/main.rs\""), "{d}");
        assert!(d.chars().count() <= MAX_DIGEST_CHARS);
    }

    #[test]
    fn limite_de_ancoras_e_respeitado() {
        let mut out = String::new();
        for i in 0..40 {
            out.push_str(&format!("error: falha {i} em src/x.rs:{i}:1\n"));
        }
        let a = anchors(&out);
        assert_eq!(a.len(), MAX_ANCHORS, "{a:?}");
    }

    #[test]
    fn stub_carrega_digest_e_ancoras() {
        let args = serde_json::json!({"pattern": "retry_after", "path": "crates"});
        let lines = vec!["crates/x.rs:9: let retry_after = 5;".to_string()];
        let s = stub(Some(("search_text", &args)), 1234, &lines);
        assert!(s.contains("[resultado compactado - 1234 chars liberados]"), "{s}");
        assert!(s.contains("search_text("), "{s}");
        assert!(s.contains("pattern=\"retry_after\""), "{s}");
        assert!(s.contains("crates/x.rs:9:"), "{s}");
        assert!(s.contains("mesmos argumentos"), "{s}");
    }

    #[test]
    fn stub_sem_ancora_diz_que_nao_ha() {
        let s = stub(None, 10, &[]);
        assert!(s.contains("sem linha-ancora"), "{s}");
        assert!(s.contains("compactado"), "{s}");
    }
}
