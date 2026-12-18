//! Resumo deterministico de um resultado de ferramenta compactado (F7.8, ADR-021).
//!
//! Quando a compactacao estiga um resultado, o texto inteiro sai do historico. Aqui a
//! pista que importa **sobrevive**: linhas-ancora (erro de compilador, `arquivo:linha`
//! de busca, `exit=` do shell, primeira linha) + o resumo da chamada (`nome(args)`).
//!
//! Zero LLM: regra lexica, estavel e testavel. O modelo le o resumo, nao o texto.

use rex_core::structure::{QueryAnswer, QueryKey};

/// Teto de linhas-ancora preservadas no stub.
pub const MAX_ANCHORS: usize = 6;
/// Teto de chars por linha-ancora.
pub const MAX_ANCHOR_CHARS: usize = 160;
/// Teto de chars do resumo da chamada.
pub const MAX_DIGEST_CHARS: usize = 120;
/// Teto de chars da linha estrutural (maior que a de ancora: carrega caminho + simbolos).
pub const MAX_STRUCT_CHARS: usize = 240;
/// Teto de simbolos citados na linha estrutural.
pub const MAX_STRUCT: usize = 4;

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

/// Linha-ancora **estrutural** (F7.19, ADR-036): o que o indice conhece da faixa de
/// linhas que foi entregue.
///
/// `estrutura: src/x.rs linhas 10-40/120 · function retry_after (12-30), struct Caixa (32-40)`
///
/// Devolve `None` quando o indice nao conhece o arquivo (`total_lines == 0`) ou quando
/// a faixa pedida comeca depois do fim do arquivo (nada foi entregue) - o stub entao
/// nao ganha linha estrutural: melhor nada que linha errada.
pub fn structural_line(key: &QueryKey, ans: &QueryAnswer) -> Option<String> {
    if ans.total_lines == 0 || key.from > ans.total_lines {
        return None;
    }
    let to = key.to.unwrap_or(ans.total_lines).min(ans.total_lines);
    let mut out = format!(
        "estrutura: {} linhas {}-{}/{}",
        key.path, key.from, to, ans.total_lines
    );
    let total = ans.symbols.len();
    if total > 0 {
        let list: Vec<String> = ans
            .symbols
            .iter()
            .take(MAX_STRUCT)
            .map(|s| {
                format!(
                    "{} {} ({}-{}){}",
                    s.kind,
                    s.name,
                    s.line,
                    s.end_line,
                    role_of(s)
                )
            })
            .collect();
        out.push_str(&format!(" · {}", list.join(", ")));
        if total > MAX_STRUCT {
            out.push_str(&format!(" (+{} outro(s))", total - MAX_STRUCT));
        }
    }
    Some(clip(&out, MAX_STRUCT_CHARS))
}

/// Papel do simbolo no grafo, em texto curto (ADR-039).
///
/// Vazio quando o indice nao conhece chamada nenhuma para ele - o stub nao inventa
/// papel. Ordem: quem ele chama, depois quem o usa.
fn role_of(s: &rex_core::StructSym) -> String {
    let mut parts: Vec<String> = Vec::new();
    parts.push(rex_core::structure::role_text(
        "chama",
        s.calls_out,
        &s.callees,
    ));
    parts.push(rex_core::structure::role_text(
        "usado por",
        s.called_by,
        &s.callers,
    ));
    parts.retain(|p| !p.is_empty());
    if parts.is_empty() {
        return String::new();
    }
    format!(" {}", parts.join(", "))
}

/// Traduz a releitura pos-compactacao em faixa de linhas (F7.20, ADR-037).
///
/// Devolve `Some([from, to])` (o formato de [`QueryKey::to_vec`]) quando os argumentos
/// sao exatamente os da chamada que foi estigada - mesma ferramenta, mesmos argumentos.
/// Assim `read_file` de uma faixa ja resumida (que voltaria a gastar a janela inteira)
/// e servido pelo indice com os simbolos que estavam ali.
///
/// Regras:
/// - `read_file` cujo `args` **e** o `args` do stub (`==`, ou seja, chave canonica);
/// - o mesmo `path` tambem pode vir em ordem de chave diferente (mesmo Value);
/// - `read_files` e `read_file` sem `path` valido: nada (a chamada agrupada pode ter
///   varias faixas - o indice responde uma por vez, quem chama itera);
/// - qualquer outra ferramenta (`search_text`, `run_command`, `web_fetch`): nada.
pub fn resolve_range(
    prev: &str,
    prev_args: &serde_json::Value,
    name: &str,
    args: &serde_json::Value,
) -> Option<Vec<u32>> {
    if prev != name || name != "read_file" || prev_args != args {
        return None;
    }
    // A faixa sai de `keys_of` (rex-core): a MESMA traducao que a antecipacao e a
    // consulta estrutural usam. Nada de reimplementar `offset`/`limit` aqui.
    let key = rex_core::structure::keys_of(name, args)
        .into_iter()
        .next()?;
    Some(key.to_vec())
}

/// O stub que substitui o resultado inteiro no historico.
///
/// Mantem o prefixo `[resultado compactado` (contrato observavel das metricas e dos
/// testes) e carrega o resumo da chamada, as linhas-ancora estruturais (ADR-036) e as
/// lexicais (ADR-021).
pub fn stub(
    call: Option<(&str, &serde_json::Value)>,
    content_chars: usize,
    anchor_lines: &[String],
    structural: &[String],
) -> String {
    let mut out = format!("[resultado compactado - {content_chars} chars liberados]");
    if let Some((name, args)) = call {
        out.push_str(&format!(" {name}{}", digest(args)));
    }
    out.push('\n');
    if anchor_lines.is_empty() && structural.is_empty() {
        out.push_str("  (sem linha-ancora: resultado sem erro nem localizacao)\n");
    } else {
        for s in structural {
            out.push_str(&format!("  {s}\n"));
        }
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
        let s = stub(Some(("search_text", &args)), 1234, &lines, &[]);
        assert!(
            s.contains("[resultado compactado - 1234 chars liberados]"),
            "{s}"
        );
        assert!(s.contains("search_text("), "{s}");
        assert!(s.contains("pattern=\"retry_after\""), "{s}");
        assert!(s.contains("crates/x.rs:9:"), "{s}");
        assert!(s.contains("mesmos argumentos"), "{s}");
    }

    #[test]
    fn stub_sem_ancora_diz_que_nao_ha() {
        let s = stub(None, 10, &[], &[]);
        assert!(s.contains("sem linha-ancora"), "{s}");
        assert!(s.contains("compactado"), "{s}");
    }

    // --- ancora estrutural (ADR-036) ---------------------------------------

    fn sym(name: &str, kind: &str, line: u32, end_line: u32) -> rex_core::StructSym {
        rex_core::StructSym {
            name: name.to_string(),
            kind: kind.to_string(),
            line,
            end_line,
            clipped: false,
            calls_out: 0,
            called_by: 0,
            callees: Vec::new(),
            callers: Vec::new(),
        }
    }

    // --- releitura resolvida pelo indice (ADR-037) -------------------------

    #[test]
    fn releitura_exige_mesma_ferramenta_e_mesmos_argumentos() {
        let a = serde_json::json!({"path": "src/x.rs", "limit": 30});
        let b = serde_json::json!({"limit": 30, "path": "src/x.rs"});
        assert_eq!(
            resolve_range("read_file", &a, "read_file", &b),
            Some(vec![1, 30]),
            "a ordem das chaves nao muda os argumentos"
        );
        // Argumento diferente: nao e a mesma faixa.
        let outro = serde_json::json!({"path": "src/x.rs", "limit": 20});
        assert_eq!(resolve_range("read_file", &a, "read_file", &outro), None);
        // Outra ferramenta que nao le faixa de linhas.
        assert_eq!(resolve_range("search_text", &a, "search_text", &a), None);
        assert_eq!(resolve_range("read_file", &a, "read_files", &a), None);
        // Sem `path` (leitura agrupada): nada a resolver aqui.
        let sem = serde_json::json!({"paths": ["src/x.rs"]});
        assert_eq!(resolve_range("read_files", &sem, "read_files", &sem), None);
    }

    #[test]
    fn releitura_sem_limit_superior_vai_ate_o_fim() {
        let a = serde_json::json!({"path": "./src/x.rs"});
        assert_eq!(
            resolve_range("read_file", &a, "read_file", &a),
            Some(vec![1, 0])
        );
        let com_offset = serde_json::json!({"path": "src/x.rs", "offset": 40, "limit": 25});
        assert_eq!(
            resolve_range("read_file", &com_offset, "read_file", &com_offset),
            Some(vec![40, 64])
        );
    }

    #[test]
    fn estrutura_lista_os_simbolos_da_faixa_lida() {
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: Some(40),
        };
        let ans = QueryAnswer {
            symbols: vec![
                sym("retry_after", "function", 12, 30),
                sym("Caixa", "struct", 32, 40),
            ],
            total_lines: 120,
            lang: "rust".into(),
        };
        let l = structural_line(&key, &ans).expect("tem linha estrutural");
        assert!(l.starts_with("estrutura: src/x.rs linhas 1-40/120"), "{l}");
        assert!(l.contains("function retry_after (12-30)"), "{l}");
        assert!(l.contains("struct Caixa (32-40)"), "{l}");
    }

    #[test]
    fn faixa_sem_limite_superior_vai_ate_o_fim_do_arquivo() {
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: None,
        };
        let ans = QueryAnswer {
            symbols: vec![],
            total_lines: 120,
            lang: "rust".into(),
        };
        let l = structural_line(&key, &ans).expect("tem linha");
        assert!(l.contains("linhas 1-120/120"), "{l}");
        // Sem simbolo: a linha existe (o arquivo e conhecido), mas nao inventa lista.
        assert!(!l.contains("·"), "{l}");
    }

    #[test]
    fn arquivo_desconhecido_ou_faixa_alem_do_fim_nao_gera_linha() {
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: None,
        };
        // `total_lines == 0` = indice nao conhece o arquivo.
        assert!(structural_line(&key, &QueryAnswer::default()).is_none());
        // Faixa comecando depois do fim: nada foi entregue.
        let ans = QueryAnswer {
            symbols: vec![],
            total_lines: 10,
            lang: "rust".into(),
        };
        let depois = QueryKey {
            path: "src/x.rs".into(),
            from: 11,
            to: None,
        };
        assert!(structural_line(&depois, &ans).is_none());
    }

    #[test]
    fn estrutura_respeita_o_teto_e_conta_o_resto() {
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: None,
        };
        let symbols: Vec<_> = (0..(MAX_STRUCT + 3))
            .map(|i| sym(&format!("f{i}"), "function", i as u32 + 1, i as u32 + 2))
            .collect();
        let ans = QueryAnswer {
            symbols,
            total_lines: 50,
            lang: "rust".into(),
        };
        let l = structural_line(&key, &ans).unwrap();
        assert!(l.contains("(+3 outro(s))"), "{l}");
        assert!(l.chars().count() <= MAX_STRUCT_CHARS, "{l}");
        assert!(!l.contains("f4 "), "o quinto simbolo nao entra: {l}");
    }

    /// A linha estrutural entra no stub **antes** das ancoras lexicais: e a primeira
    /// coisa que o modelo le depois do cabecalho.
    #[test]
    fn stub_traz_estrutura_antes_das_ancoras() {
        let args = serde_json::json!({"path": "src/x.rs", "limit": 40});
        let anchors = vec!["error[E0308]: tipos diferentes".to_string()];
        let strukt = vec!["estrutura: src/x.rs linhas 1-40/120 · function foo (3-9)".to_string()];
        let s = stub(Some(("read_file", &args)), 900, &anchors, &strukt);
        let pos_e = s.find("estrutura:").expect("estrutura no stub");
        let pos_a = s.find("error[E0308]").expect("ancora no stub");
        assert!(pos_e < pos_a, "estrutura vem primeiro: {s}");
        assert!(s.contains("function foo (3-9)"), "{s}");
    }

    // --- papel do simbolo no grafo (ADR-039) -------------------------------

    #[test]
    fn estrutura_mostra_o_papel_do_simbolo() {
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: Some(40),
        };
        let ans = QueryAnswer {
            symbols: vec![
                rex_core::StructSym {
                    name: "retry_after".into(),
                    kind: "function".into(),
                    line: 12,
                    end_line: 30,
                    clipped: false,
                    calls_out: 2,
                    called_by: 7,
                    callees: Vec::new(),
                    callers: Vec::new(),
                },
                sym("Caixa", "struct", 32, 40),
            ],
            total_lines: 120,
            lang: "rust".into(),
        };
        let l = structural_line(&key, &ans).expect("tem linha estrutural");
        assert!(
            l.contains("function retry_after (12-30) chama 2, usado por 7"),
            "{l}"
        );
        // Sem chamada conhecida, a linha continua como antes (nao inventa papel).
        assert!(l.contains("struct Caixa (32-40)"), "{l}");
        assert!(!l.contains("struct Caixa (32-40) chama"), "{l}");
    }

    #[test]
    fn papel_so_com_um_lado_aparece() {
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: None,
        };
        let ans = QueryAnswer {
            symbols: vec![rex_core::StructSym {
                name: "api".into(),
                kind: "function".into(),
                line: 1,
                end_line: 5,
                clipped: false,
                calls_out: 0,
                called_by: 3,
                callees: Vec::new(),
                callers: Vec::new(),
            }],
            total_lines: 5,
            lang: "rust".into(),
        };
        let l = structural_line(&key, &ans).unwrap();
        assert!(l.contains("function api (1-5) usado por 3"), "{l}");
        assert!(!l.contains("chama"), "zero de um lado nao vira texto: {l}");
    }

    // --- papel com nomes (F7.26, ADR-043) ----------------------------------

    #[test]
    fn estrutura_nomeia_o_papel_quando_sao_poucos() {
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: Some(40),
        };
        let ans = QueryAnswer {
            symbols: vec![rex_core::StructSym {
                name: "hub".into(),
                kind: "function".into(),
                line: 5,
                end_line: 7,
                clipped: false,
                calls_out: 1,
                called_by: 2,
                callees: vec!["folha".into()],
                callers: vec!["usa".into(), "usa2".into()],
            }],
            total_lines: 40,
            lang: "rust".into(),
        };
        let l = structural_line(&key, &ans).expect("tem linha estrutural");
        assert!(
            l.contains("function hub (5-7) chama folha, usado por usa/usa2"),
            "{l}"
        );
    }

    #[test]
    fn nome_com_contagem_dessincronizada_cai_no_numero() {
        // `calls_out` diz 9 mas a lista traz 1: com lista que nao fecha com a
        // contagem, o numero e a unica verdade que sobra.
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: None,
        };
        let ans = QueryAnswer {
            symbols: vec![rex_core::StructSym {
                name: "hub".into(),
                kind: "function".into(),
                line: 1,
                end_line: 3,
                clipped: false,
                calls_out: 9,
                called_by: 0,
                callees: vec!["so_um".into()],
                callers: Vec::new(),
            }],
            total_lines: 3,
            lang: "rust".into(),
        };
        let l = structural_line(&key, &ans).unwrap();
        assert!(l.contains("function hub (1-3) chama 9"), "{l}");
        assert!(!l.contains("so_um"), "lista incompleta nao vira pista: {l}");
    }

    #[test]
    fn nome_longo_ainda_cabe_no_teto_da_linha() {
        let key = QueryKey {
            path: "src/x.rs".into(),
            from: 1,
            to: None,
        };
        let ans = QueryAnswer {
            symbols: vec![rex_core::StructSym {
                name: "hub".into(),
                kind: "function".into(),
                line: 1,
                end_line: 2,
                clipped: false,
                calls_out: 4,
                called_by: 4,
                callees: (0..4)
                    .map(|i| format!("chamada_com_nome_longo_{i}"))
                    .collect(),
                callers: (0..4)
                    .map(|i| format!("chamador_com_nome_longo_{i}"))
                    .collect(),
            }],
            total_lines: 2,
            lang: "rust".into(),
        };
        let l = structural_line(&key, &ans).unwrap();
        assert!(
            l.chars().count() <= MAX_STRUCT_CHARS,
            "teto de {} chars estourado ({}): {l}",
            MAX_STRUCT_CHARS,
            l.chars().count()
        );
    }
}
