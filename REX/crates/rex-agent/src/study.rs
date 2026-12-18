//! Arquivo em estudo: aquisicao de contexto **durante** o turno (F8.6, ADR-049).
//!
//! O buraco que este modulo tapa: o chassi so' adquiria contexto **antes** da
//! primeira volta (a antecipacao, ADR-002). Se o modelo descobrisse o arquivo no
//! meio do turno e o lesse em subfaixas (o caso normal: `read_file` com `offset`/
//! `limit`), ele pagava uma volta por faixa, e cada compactacao seguinte estigava o
//! que ja tinha lido — o ciclo "le -> compacta -> le" queima voltas e tokens.
//!
//! Aqui o agente **observa as entregas** (os grants que cada leitura devolveu) e,
//! quando o mesmo arquivo passa de [`STUDY_READS`] leituras **e** de
//! [`STUDY_PERCENT`]% das linhas, le o arquivo uma vez e o materializa inteiro em
//! `messages[0]` — que e' imune a compactacao. Os resultados antigos daquele arquivo
//! viram stub: o texto deixa de viajar duplicado.
//!
//! Zero LLM, zero heuristica probabilistica: contagem de linhas entregues.

use std::collections::BTreeMap;

use rex_core::Grant;

/// Leituras do mesmo arquivo que disparam a materializacao inteira.
pub const STUDY_READS: u32 = 2;
/// Fracao minima do arquivo ja' entregue, em pontos percentuais.
pub const STUDY_PERCENT: u32 = 25;

/// O que ja' foi entregue de um arquivo neste turno.
#[derive(Debug, Clone, Default)]
struct Seen {
    /// Quantas leituras distintas (chamadas) entregaram faixas deste arquivo.
    reads: u32,
    /// Faixas entregues, para medir a **uniao** (subfaixas sobrepostas nao contam duas vezes).
    ranges: Vec<(u32, u32)>,
    /// Total de linhas que o indice/ferramenta conhece do arquivo.
    total: u32,
}

impl Seen {
    fn covered(&self) -> u32 {
        union_len(&self.ranges)
    }
}

/// Tamanho da uniao de faixas 1-based inclusivas.
fn union_len(ranges: &[(u32, u32)]) -> u32 {
    if ranges.is_empty() {
        return 0;
    }
    let mut sorted: Vec<(u32, u32)> = ranges
        .iter()
        .filter(|(a, b)| b >= a)
        .copied()
        .collect();
    if sorted.is_empty() {
        return 0;
    }
    sorted.sort_unstable();
    let mut total = 0u32;
    let (mut lo, mut hi) = sorted[0];
    for (a, b) in sorted.into_iter().skip(1) {
        if a <= hi.saturating_add(1) {
            hi = hi.max(b);
        } else {
            total += hi - lo + 1;
            lo = a;
            hi = b;
        }
    }
    total + hi - lo + 1
}

/// Acompanha, ao longo do turno, o que ja' foi lido de cada arquivo.
#[derive(Debug, Default)]
pub struct StudyTracker {
    seen: BTreeMap<String, Seen>,
    /// Arquivos que cruzaram o limiar e ainda nao foram materializados.
    ready: Vec<String>,
    /// Arquivos ja' materializados (nao materializa duas vezes).
    injected: Vec<String>,
    budget: usize,
}

impl StudyTracker {
    pub fn new(budget: usize) -> Self {
        Self {
            budget,
            ..Self::default()
        }
    }

    /// Registra as entregas de uma leitura (`file:<path>`), devolvendo nada:
    /// o que virou "pronto" sai em [`StudyTracker::ready`].
    pub fn observe(&mut self, grants: &[Grant]) {
        for g in grants {
            let Some(path) = g.key.strip_prefix("file:") else {
                continue;
            };
            if self.injected.iter().any(|p| p == path) {
                continue;
            }
            let entry = self.seen.entry(path.to_string()).or_default();
            let antes = entry.covered();
            entry.reads += 1;
            entry.total = entry.total.max(g.total);
            entry.ranges.push((g.from, g.to));
            // Progresso = esta leitura cobriu linhas que ainda nao estavam na janela.
            // Repetir a MESMA faixa nao e' estudar: e' pedir de novo o que ja' foi
            // entregue (e o gate de cobertura ja' barra isso). Sem esta guarda, uma
            // releitura bloqueada por dependencia de escrita materializaria o arquivo
            // inteiro e furaria aquele contrato (ADR-038).
            let progresso = entry.covered() > antes;
            let crossed = progresso
                && entry.reads >= STUDY_READS
                && entry.total > 0
                && entry.covered().saturating_mul(100) >= entry.total.saturating_mul(STUDY_PERCENT);
            if crossed && !self.ready.iter().any(|p| p == path) {
                self.ready.push(path.to_string());
            }
        }
    }

    /// Arquivos prontos para materializar (drena a fila).
    pub fn take_ready(&mut self) -> Vec<String> {
        std::mem::take(&mut self.ready)
    }

    /// Marca o arquivo como materializado. Devolve `false` se ja' estava.
    pub fn mark_injected(&mut self, path: &str) -> bool {
        if self.injected.iter().any(|p| p == path) {
            return false;
        }
        self.injected.push(path.to_string());
        true
    }

    /// Consome orcamento; devolve `false` quando o bloco nao cabe mais.
    pub fn spend(&mut self, chars: usize) -> bool {
        if chars > self.budget {
            return false;
        }
        self.budget -= chars;
        true
    }

    /// Quantos arquivos ja' foram materializados neste turno.
    pub fn injected_count(&self) -> usize {
        self.injected.len()
    }
}

/// Bloco pronto para `messages[0]`, no **mesmo formato** da antecipacao (ADR-002):
/// o modelo ve' uma forma so', venha o texto de antes ou de durante o turno.
pub fn block(path: &str, content: &str, lines: u32) -> String {
    format!("\n=== ARQUIVO EM ESTUDO: {path} ({lines} linhas) ===\n{content}\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn grant(path: &str, from: u32, to: u32, total: u32) -> Grant {
        Grant {
            key: format!("file:{path}"),
            from,
            to,
            total,
        }
    }

    #[test]
    fn uma_leitura_nao_basta() {
        let mut t = StudyTracker::new(10_000);
        t.observe(&[grant("a.rs", 1, 80, 100)]);
        assert!(t.take_ready().is_empty(), "1 leitura nao materializa");
    }

    #[test]
    fn duas_leituras_com_um_quarto_do_arquivo_materializam() {
        let mut t = StudyTracker::new(10_000);
        t.observe(&[grant("a.rs", 1, 15, 100)]);
        assert!(t.take_ready().is_empty());
        t.observe(&[grant("a.rs", 16, 30, 100)]);
        assert_eq!(t.take_ready(), vec!["a.rs".to_string()]);
    }

    #[test]
    fn duas_leituras_de_poucas_linhas_nao_materializam() {
        let mut t = StudyTracker::new(10_000);
        t.observe(&[grant("a.rs", 1, 5, 400)]);
        t.observe(&[grant("a.rs", 6, 10, 400)]);
        assert!(t.take_ready().is_empty(), "10 de 400 linhas = 2,5%");
    }

    #[test]
    fn subfaixas_sobrepostas_nao_contam_duas_vezes() {
        let mut t = StudyTracker::new(10_000);
        // Mesma faixa lida duas vezes: uniao = 40 linhas de 400 = 10%, nao materializa.
        t.observe(&[grant("a.rs", 1, 40, 400)]);
        t.observe(&[grant("a.rs", 1, 40, 400)]);
        assert!(t.take_ready().is_empty());
    }

    /// Repetir a MESMA faixa nao e' estudar: sem esta guarda, uma releitura barrada
    /// por dependencia de escrita (ADR-038) materializaria o arquivo e furaria o
    /// contrato do `batch` (regressao vista em `reread_batch_e2e`).
    #[test]
    fn reler_a_mesma_faixa_nao_materializa() {
        let mut t = StudyTracker::new(10_000);
        t.observe(&[grant("a.rs", 1, 8, 12)]);
        t.observe(&[grant("a.rs", 1, 8, 12)]);
        t.observe(&[grant("a.rs", 1, 8, 12)]);
        assert!(t.take_ready().is_empty(), "faixa repetida nao e' progresso");
    }

    /// Ja' com metade do arquivo visto, uma leitura que traz linhas NOVAS fecha o
    /// limiar — e' o caso que o F8.6 existe para atender.
    #[test]
    fn leitura_com_linhas_novas_fecha_o_limiar() {
        let mut t = StudyTracker::new(10_000);
        t.observe(&[grant("a.rs", 1, 60, 100)]);
        assert!(t.take_ready().is_empty(), "1 leitura ainda nao basta");
        t.observe(&[grant("a.rs", 1, 60, 100)]);
        assert!(t.take_ready().is_empty(), "repeticao nao conta");
        t.observe(&[grant("a.rs", 61, 70, 100)]);
        assert_eq!(t.take_ready(), vec!["a.rs".to_string()]);
    }

    #[test]
    fn arquivo_ja_materializado_nao_volta_para_a_fila() {
        let mut t = StudyTracker::new(10_000);
        t.observe(&[grant("a.rs", 1, 60, 100)]);
        t.observe(&[grant("a.rs", 61, 80, 100)]);
        assert_eq!(t.take_ready().len(), 1);
        assert!(t.mark_injected("a.rs"));
        assert!(!t.mark_injected("a.rs"));
        t.observe(&[grant("a.rs", 81, 90, 100)]);
        assert!(t.take_ready().is_empty());
    }

    #[test]
    fn orcamento_limita_a_materializacao() {
        let mut t = StudyTracker::new(50);
        assert!(t.spend(40));
        assert!(!t.spend(40), "nao cabe mais");
        assert!(t.spend(10));
    }

    #[test]
    fn leitura_que_nao_e_de_arquivo_e_ignorada() {
        let mut t = StudyTracker::new(10_000);
        let web = Grant {
            key: "web:https://x.test/".into(),
            from: 1,
            to: 10,
            total: 10,
        };
        t.observe(std::slice::from_ref(&web));
        t.observe(&[web]);
        assert!(t.take_ready().is_empty());
    }

    #[test]
    fn bloco_tem_o_mesmo_formato_da_antecipacao() {
        let b = block("src/a.rs", "fn a() {}\nfn b() {}\n", 2);
        assert!(b.contains("=== ARQUIVO EM ESTUDO: src/a.rs (2 linhas) ==="), "{b}");
        assert!(b.contains("fn b() {}"), "{b}");
    }
}
