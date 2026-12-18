use rex_core::message::Grant;

/// Conjunto de faixas `[from, to]` (1-based, inclusivas) mescladas.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RangeSet {
    ranges: Vec<(u32, u32)>,
}

impl RangeSet {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn add(&mut self, from: u32, to: u32) {
        if to < from {
            return;
        }
        self.ranges.push((from, to));
        self.ranges.sort_unstable();
        let mut merged: Vec<(u32, u32)> = Vec::with_capacity(self.ranges.len());
        for (f, t) in self.ranges.drain(..) {
            match merged.last_mut() {
                Some((_, last_to)) if f <= last_to.saturating_add(1) => {
                    *last_to = (*last_to).max(t);
                }
                _ => merged.push((f, t)),
            }
        }
        self.ranges = merged;
    }

    /// A faixa pedida ja esta inteiramente coberta?
    pub fn covers(&self, from: u32, to: u32) -> bool {
        if to < from {
            return false;
        }
        self.ranges.iter().any(|(f, t)| *f <= from && *t >= to)
    }

    /// Quantas linhas distintas ja foram entregues.
    pub fn covered_lines(&self) -> u32 {
        self.ranges
            .iter()
            .map(|(f, t)| t.saturating_sub(*f) + 1)
            .sum()
    }

    pub fn ranges(&self) -> &[(u32, u32)] {
        &self.ranges
    }

    pub fn is_empty(&self) -> bool {
        self.ranges.is_empty()
    }
}

/// Estado de um documento (arquivo ou pagina web).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Entry {
    /// Tamanho conhecido do documento (linhas do arquivo ou blocos da pagina).
    pub total: u32,
    pub ranges: RangeSet,
    pub deliveries: u32,
}

/// Cobertura de todos os documentos vistos no turno.
#[derive(Debug, Clone, Default)]
pub struct Coverage {
    entries: std::collections::BTreeMap<String, Entry>,
}

/// Decisao do gate de leitura.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Gate {
    Allow,
    Blocked(String),
}

impl Coverage {
    pub fn new() -> Self {
        Self::default()
    }

    /// Reconstroi a cobertura a partir dos grants vivos.
    pub fn from_grants(grants: &[Grant]) -> Self {
        let mut cov = Coverage::new();
        for g in grants {
            cov.record(&g.key, g.from, g.to, g.total);
        }
        cov
    }

    pub fn record(&mut self, key: &str, from: u32, to: u32, total: u32) {
        let entry = self.entries.entry(key.to_string()).or_default();
        entry.total = entry.total.max(total);
        entry.ranges.add(from, to);
        entry.deliveries += 1;
    }

    pub fn entry(&self, key: &str) -> Option<&Entry> {
        self.entries.get(key)
    }

    pub fn keys(&self) -> impl Iterator<Item = &String> {
        self.entries.keys()
    }

    pub fn total_covered_lines(&self) -> u32 {
        self.entries
            .values()
            .map(|e| e.ranges.covered_lines())
            .sum()
    }

    /// Esta completo (todas as linhas/blocos entregues e visiveis)?
    pub fn is_complete(&self, key: &str) -> bool {
        match self.entries.get(key) {
            Some(e) if e.total > 0 => e.ranges.covers(1, e.total),
            _ => false,
        }
    }
}

/// Gate: bloqueia apenas o que ja esta **integralmente** visivel.
/// Entrega parcial nao bloqueia - falta conteudo e pedido legitimo.
pub fn gate_read(cov: &Coverage, key: &str, from: u32, to: u32, total: u32) -> Gate {
    if let Some(entry) = cov.entry(key) {
        if entry.ranges.covers(from, to) {
            return Gate::Blocked(format!(
                "faixa {from}-{to} de {key} ja entregue (coberto: {}/{})",
                entry.ranges.covered_lines(),
                entry.total.max(total)
            ));
        }
        if entry.total > 0 && entry.ranges.covers(1, entry.total) {
            return Gate::Blocked(format!(
                "{key} ja entregue por inteiro ({} linhas)",
                entry.total
            ));
        }
    }
    Gate::Allow
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn faixas_mesclam_adjacentes() {
        let mut rs = RangeSet::new();
        rs.add(1, 10);
        rs.add(11, 20);
        rs.add(30, 40);
        assert_eq!(rs.ranges(), &[(1, 20), (30, 40)]);
        assert_eq!(rs.covered_lines(), 31);
    }

    #[test]
    fn gate_bloqueia_so_o_que_esta_coberto() {
        let mut cov = Coverage::new();
        cov.record("file:a.py", 1, 50, 200);
        // faixa ainda nao entregue: pedido legitimo
        assert_eq!(gate_read(&cov, "file:a.py", 60, 70, 200), Gate::Allow);
        // faixa ja visivel: bloqueada
        assert!(matches!(
            gate_read(&cov, "file:a.py", 10, 20, 200),
            Gate::Blocked(_)
        ));
        assert!(matches!(
            gate_read(&cov, "file:a.py", 1, 50, 200),
            Gate::Blocked(_)
        ));
    }

    #[test]
    fn documento_completo_bloqueia_qualquer_faixa() {
        let mut cov = Coverage::new();
        cov.record("web:https://x.test/", 1, 12, 12);
        assert!(cov.is_complete("web:https://x.test/"));
        assert!(matches!(
            gate_read(&cov, "web:https://x.test/", 3, 5, 12),
            Gate::Blocked(_)
        ));
    }

    #[test]
    fn cobertura_vem_dos_grants() {
        let grants = vec![Grant {
            key: "file:a.py".into(),
            from: 1,
            to: 40,
            total: 100,
        }];
        let cov = Coverage::from_grants(&grants);
        assert_eq!(cov.entry("file:a.py").unwrap().ranges.covered_lines(), 40);
    }
}
