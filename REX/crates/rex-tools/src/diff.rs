//! Diff por linhas (LCS) para a janela, para o modelo e para a aprovacao (F7.12).
//!
//! Nao e um `git diff`: e o minimo honesto — operacoes por linha, hunks com contexto e
//! contagem de linhas somadas/removidas. Depois de um `write_file`/`edit_file` o
//! resultado passa a carregar o diff, entao **o modelo nao precisa reler o arquivo**
//! para saber o que mudou (economia de volta).

use std::fmt::Write;

/// Linhas somadas e removidas entre duas versoes.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct DiffStats {
    pub added: usize,
    pub removed: usize,
}

/// Teto de celulas do LCS (`linhas_a x linhas_b`): acima disso nao vale o custo.
const MAX_CELLS: usize = 1_200_000;

/// Uma operacao do diff: `' '` contexto, `'-'` removida, `'+'` somada.
type Op<'a> = (char, &'a str);

/// LCS por linhas. `None` quando grande demais (o chamador degrada).
fn lcs_ops<'a>(a: &[&'a str], b: &[&'a str]) -> Option<Vec<Op<'a>>> {
    let (n, m) = (a.len(), b.len());
    if n.saturating_mul(m) > MAX_CELLS {
        return None;
    }
    // dp[i][j] = LCS de a[i..] e b[j..]
    let mut dp = vec![vec![0u32; m + 1]; n + 1];
    for i in (0..n).rev() {
        for j in (0..m).rev() {
            dp[i][j] = if a[i] == b[j] {
                dp[i + 1][j + 1] + 1
            } else {
                dp[i + 1][j].max(dp[i][j + 1])
            };
        }
    }
    let mut ops = Vec::with_capacity(n + m);
    let (mut i, mut j) = (0, 0);
    while i < n && j < m {
        if a[i] == b[j] {
            ops.push((' ', a[i]));
            i += 1;
            j += 1;
        } else if dp[i + 1][j] >= dp[i][j + 1] {
            ops.push(('-', a[i]));
            i += 1;
        } else {
            ops.push(('+', b[j]));
            j += 1;
        }
    }
    while i < n {
        ops.push(('-', a[i]));
        i += 1;
    }
    while j < m {
        ops.push(('+', b[j]));
        j += 1;
    }
    Some(ops)
}

/// Contagem de linhas somadas/removidas. Sem LCS (arquivo grande) devolve o total bruto.
pub fn stats(before: &str, after: &str) -> DiffStats {
    let a: Vec<&str> = before.lines().collect();
    let b: Vec<&str> = after.lines().collect();
    match lcs_ops(&a, &b) {
        Some(ops) => DiffStats {
            added: ops.iter().filter(|(k, _)| *k == '+').count(),
            removed: ops.iter().filter(|(k, _)| *k == '-').count(),
        },
        None => DiffStats {
            added: b.len(),
            removed: a.len(),
        },
    }
}

/// Diff unificado com `ctx` linhas de contexto. String vazia quando nada mudou.
pub fn unified(path: &str, before: &str, after: &str, ctx: usize) -> String {
    let a: Vec<&str> = before.lines().collect();
    let b: Vec<&str> = after.lines().collect();
    let Some(ops) = lcs_ops(&a, &b) else {
        return format!("--- a/{path}\n+++ b/{path}\n[diff omitido: arquivo grande demais]\n");
    };
    let changed: Vec<usize> = ops
        .iter()
        .enumerate()
        .filter(|(_, (k, _))| *k != ' ')
        .map(|(i, _)| i)
        .collect();
    if changed.is_empty() {
        return String::new();
    }

    // Agrupa as mudancas em hunks separados por mais de `2*ctx` linhas de contexto.
    let mut hunks: Vec<(usize, usize)> = Vec::new();
    let mut start = changed[0].saturating_sub(ctx);
    let mut end = (changed[0] + ctx + 1).min(ops.len());
    for &c in changed.iter().skip(1) {
        let s = c.saturating_sub(ctx);
        let e = (c + ctx + 1).min(ops.len());
        if s <= end {
            end = end.max(e);
        } else {
            hunks.push((start, end));
            start = s;
            end = e;
        }
    }
    hunks.push((start, end));

    let mut out = String::new();
    let _ = writeln!(out, "--- a/{path}");
    let _ = writeln!(out, "+++ b/{path}");
    for (s, e) in hunks {
        // Linhas de origem/destino no inicio do hunk.
        let old_before = ops[..s].iter().filter(|(k, _)| *k != '+').count();
        let new_before = ops[..s].iter().filter(|(k, _)| *k != '-').count();
        let old_count = ops[s..e].iter().filter(|(k, _)| *k != '+').count();
        let new_count = ops[s..e].iter().filter(|(k, _)| *k != '-').count();
        let _ = writeln!(
            out,
            "@@ -{},{} +{},{} @@",
            old_before + 1,
            old_count,
            new_before + 1,
            new_count
        );
        for (k, line) in &ops[s..e] {
            let _ = writeln!(out, "{k}{line}");
        }
    }
    out
}

/// Diff pronto para caber num prompt/evento: corta por caracteres e avisa.
pub fn preview(path: &str, before: &str, after: &str, ctx: usize, max_chars: usize) -> String {
    let full = unified(path, before, after, ctx);
    if full.chars().count() <= max_chars {
        return full;
    }
    let cut: String = full.chars().take(max_chars).collect();
    format!("{cut}\n[...diff cortado em {max_chars} chars...]\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sem_mudanca_nao_gera_diff() {
        let same = "a\nb\nc\n";
        assert_eq!(unified("x.txt", same, same, 2), "");
        assert_eq!(
            stats(same, same),
            DiffStats {
                added: 0,
                removed: 0
            }
        );
    }

    #[test]
    fn uma_linha_trocada_aparece_como_menos_e_mais() {
        let d = unified("x.txt", "a\nb\nc\n", "a\nB\nc\n", 1);
        assert!(d.contains("--- a/x.txt"), "{d}");
        assert!(d.contains("+++ b/x.txt"), "{d}");
        assert!(d.contains("-b"), "{d}");
        assert!(d.contains("+B"), "{d}");
        assert!(d.contains("@@ "), "{d}");
        assert_eq!(
            stats("a\nb\nc\n", "a\nB\nc\n"),
            DiffStats {
                added: 1,
                removed: 1
            }
        );
    }

    #[test]
    fn linha_somada_e_removida_contam_certo() {
        let before = "a\nb\n";
        let after = "a\nb\nc\nd\n";
        assert_eq!(
            stats(before, after),
            DiffStats {
                added: 2,
                removed: 0
            }
        );
        let d = unified("x.txt", before, after, 0);
        assert!(d.contains("+c") && d.contains("+d"), "{d}");
        assert!(!d.contains("-a"), "{d}");
    }

    #[test]
    fn hunks_distantes_ficam_separados() {
        let before: String = (1..=30).map(|i| format!("linha {i}\n")).collect();
        let after = before.replacen("linha 2\n", "linha DOIS\n", 1).replacen(
            "linha 28\n",
            "linha VINTE E OITO\n",
            1,
        );
        let d = unified("x.txt", &before, &after, 1);
        assert_eq!(d.matches("@@ ").count(), 2, "dois hunks separados:\n{d}");
        assert!(d.contains("-linha 2"), "{d}");
        assert!(d.contains("+linha VINTE E OITO"), "{d}");
    }

    #[test]
    fn preview_corta_em_chars_e_avisa() {
        let before: String = (1..=200).map(|i| format!("linha {i}\n")).collect();
        let after: String = (1..=200).map(|i| format!("nova {i}\n")).collect();
        let p = preview("x.txt", &before, &after, 1, 200);
        assert!(p.chars().count() <= 200 + 60, "{}", p.chars().count());
        assert!(p.contains("diff cortado em 200 chars"), "{p}");
    }
}
