//! Blocos `§n` de texto limpo: a unidade enderecavel da leitura web.
//!
//! Um bloco = um paragrafo (separado por linha em branco). `select` escolhe blocos dentro
//! de um orcamento de caracteres, priorizando os que citam o termo de `focus`, e devolve
//! sempre na ordem original da pagina (o modelo le a sequencia, nao um mosaico).

use rex_core::text::{collapse_spaces, truncate_chars};

/// Um paragrafo numerado da pagina.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Block {
    /// Indice 1-based na pagina (aparece como `§1`, `§2`...).
    pub index: u32,
    pub text: String,
}

/// Resultado de `select`: os blocos que cabem no orcamento.
#[derive(Debug, Clone, Default)]
pub struct Selection {
    pub blocks: Vec<Block>,
    /// Blocos existentes na pagina.
    pub total: usize,
    /// Blocos efetivamente entregues.
    pub delivered: usize,
    pub truncated: bool,
}

/// Divide o texto limpo em blocos `§n`.
pub fn to_blocks(text: &str) -> Vec<Block> {
    let mut out: Vec<Block> = Vec::new();
    let mut cur = String::new();
    for line in text.lines() {
        if line.trim().is_empty() {
            flush(&mut out, &mut cur);
            continue;
        }
        if !cur.is_empty() {
            cur.push('\n');
        }
        cur.push_str(line.trim_end());
    }
    flush(&mut out, &mut cur);
    out
}

fn flush(out: &mut Vec<Block>, cur: &mut String) {
    let trimmed = cur.trim();
    if !trimmed.is_empty() {
        out.push(Block {
            index: out.len() as u32 + 1,
            text: trimmed.to_string(),
        });
    }
    cur.clear();
}

/// Termos de `focus` (>= 3 chars, minusculos). Vazio = sem foco.
fn focus_terms(focus: &str) -> Vec<String> {
    focus
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|t| t.chars().count() >= 3)
        .map(|t| t.to_lowercase())
        .collect()
}

/// Custo aproximado de um bloco no contexto (`§12 ` + texto + quebra).
fn cost(block: &Block) -> usize {
    block.text.chars().count() + 8
}

/// Seleciona blocos dentro de `max_chars`, priorizando `focus` quando presente.
///
/// Sem `focus`: ordem natural. Com `focus`: primeiro os blocos que citam algum termo,
/// depois preenche com os restantes — e a saida e sempre reordenada por indice.
pub fn select(blocks: &[Block], max_chars: usize, focus: Option<&str>) -> Selection {
    let total = blocks.len();
    if total == 0 || max_chars == 0 {
        return Selection {
            blocks: Vec::new(),
            total,
            delivered: 0,
            truncated: total > 0,
        };
    }
    let terms = focus.map(focus_terms).unwrap_or_default();
    let order: Vec<usize> = if terms.is_empty() {
        (0..total).collect()
    } else {
        let mut hits = Vec::new();
        let mut rest = Vec::new();
        for (i, b) in blocks.iter().enumerate() {
            let low = b.text.to_lowercase();
            if terms.iter().any(|t| low.contains(t)) {
                hits.push(i);
            } else {
                rest.push(i);
            }
        }
        hits.extend(rest);
        hits
    };

    let mut chosen: Vec<usize> = Vec::new();
    let mut used = 0usize;
    for i in order {
        let c = cost(&blocks[i]);
        if used + c > max_chars && !chosen.is_empty() {
            continue;
        }
        chosen.push(i);
        used += c;
        if used >= max_chars {
            break;
        }
    }
    chosen.sort_unstable();

    let mut out: Vec<Block> = Vec::new();
    let mut used = 0usize;
    for i in chosen {
        let b = &blocks[i];
        let c = cost(b);
        if used + c > max_chars && !out.is_empty() {
            break;
        }
        if used + c > max_chars {
            let room = max_chars.saturating_sub(used + 8);
            if room < 40 {
                break;
            }
            out.push(Block {
                index: b.index,
                text: truncate_chars(&b.text, room).to_string(),
            });
            break;
        }
        out.push(b.clone());
        used += c;
    }
    let delivered = out.len();
    Selection {
        blocks: out,
        total,
        delivered,
        truncated: delivered < total,
    }
}

/// Formata a selecao para o prompt: titulo, `§n texto`, aviso de truncamento.
pub fn format_for_llm(title: &str, sel: &Selection, max_chars: usize) -> String {
    let mut out = String::new();
    if !title.trim().is_empty() {
        out.push_str(&format!("TITULO: {}\n", collapse_spaces(title)));
    }
    for b in &sel.blocks {
        out.push_str(&format!("§{} {}\n", b.index, b.text));
    }
    if sel.truncated {
        out.push_str(&format!(
            "[truncado: {} de {} blocos]\n",
            sel.delivered, sel.total
        ));
    }
    truncate_chars(&out, max_chars).to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn doc() -> Vec<Block> {
        to_blocks("# Titulo\n\nprimeiro paragrafo sobre indices\n\nsegundo fala de cache\n\nterceiro cita indices de novo\n")
    }

    #[test]
    fn paragrafos_viram_blocos_numerados() {
        let b = doc();
        assert_eq!(b.len(), 4);
        assert_eq!(b[0].index, 1);
        assert!(b[0].text.contains("Titulo"));
        assert_eq!(b[3].index, 4);
    }

    #[test]
    fn sem_focus_mantem_ordem_e_respeita_orcamento() {
        let b = doc();
        let sel = select(&b, 120, None);
        assert!(sel.delivered < sel.total);
        assert!(sel.truncated);
        assert!(sel.blocks.windows(2).all(|w| w[0].index < w[1].index));
    }

    #[test]
    fn focus_prioriza_blocos_com_o_termo() {
        let b = doc();
        let sel = select(&b, 90, Some("cache"));
        assert!(
            sel.blocks.iter().any(|x| x.text.contains("cache")),
            "{:?}",
            sel.blocks
        );
    }

    #[test]
    fn orcamento_enorme_entrega_tudo_sem_truncar() {
        let b = doc();
        let sel = select(&b, 10_000, None);
        assert_eq!(sel.delivered, sel.total);
        assert!(!sel.truncated);
    }

    #[test]
    fn formatacao_avisa_quando_trunca() {
        let b = doc();
        let sel = select(&b, 60, None);
        let out = format_for_llm("Meu Titulo", &sel, 1_000);
        assert!(out.contains("TITULO: Meu Titulo"), "{out}");
        assert!(out.contains("[truncado:"), "{out}");
    }
}
