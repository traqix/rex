//! Ancora **estrutural** de um resultado de leitura (F7.19, ADR-036).
//!
//! A compactacao (ADR-021) preserva linhas-ancora **lexica**: erro de compilador,
//! `arquivo:linha`, `exit=`. Para uma leitura de arquivo, porem, o que o modelo
//! precisa depois de compactado e saber **onde estava o que ele leu**: quais
//! simbolos o indice conhece naquela faixa de linhas. Com isso a releitura pede
//! `read_file(path, offset, limit)` em vez de reabrir o arquivo inteiro.
//!
//! Aqui ficam so os tipos e a traducao "chamada de leitura -> faixa de linhas".
//! A consulta mora em `rex-index` (que tem o indice) e o texto em `rex-budget`.

use serde_json::Value;

/// Um simbolo do indice que cai dentro da faixa entregue.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StructSym {
    pub name: String,
    /// Rotulo estavel do tipo (`function`, `method`, `struct`, ...).
    pub kind: String,
    /// 1-based, como no arquivo.
    pub line: u32,
    /// 1-based, inclusivo.
    pub end_line: u32,
    /// O simbolo nao caiba na faixa entregue: comeca (ou acaba) fora dela.
    ///
    /// A releitura manual (ADR-037) chega ate o fim do simbolo neste caso, e nao so
    /// ate o fim da faixa - senao a funcao sairia cortada no meio.
    pub clipped: bool,
    /// Quantos simbolos **do projeto** este chama (ADR-039).
    ///
    /// Sai do grafo de referencias (`RefGraph::callees`), nao de heuristica no texto.
    /// Zero = chamada nenhuma conhecida (ou indice sem grafo).
    pub calls_out: u32,
    /// Quantos sites do projeto referenciam este (`RefGraph::referencers`).
    pub called_by: u32,
}

/// Faixa de linhas pedida a um arquivo: 1-based, inclusiva. `to = None` = ate o fim.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub struct QueryKey {
    /// Caminho relativo ao workspace, com `/`.
    pub path: String,
    pub from: u32,
    pub to: Option<u32>,
}

/// O que o indice responde para um `QueryKey`. `total_lines == 0` = arquivo
/// desconhecido (fora do indice, extensao sem suporte ou apagado) - e entao o stub
/// nao ganha linha estrutural: melhor nada que linha errada.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct QueryAnswer {
    pub symbols: Vec<StructSym>,
    pub total_lines: u32,
    pub lang: String,
}

impl QueryKey {
    /// Indice (0-based) no vetor canonico `['path', from, limit]`.
    ///
    /// E assim que a faixa resolvida viaja entre crates sem Json: `rex-budget`
    /// devolve `Vec<u32>` e quem le sabe a ordem (ADR-037).
    pub fn to_vec(&self) -> Vec<u32> {
        vec![self.from, self.to.unwrap_or(0)]
    }

    /// Le de volta o que [`QueryKey::to_vec`] gerou, com o caminho a parte.
    pub fn from_vec(path: &str, v: &[u32]) -> QueryKey {
        QueryKey {
            path: normalize_path(path),
            from: v.first().copied().unwrap_or(1).max(1),
            to: v.get(1).copied().filter(|t| *t > 0),
        }
    }
}

/// Faixa ampliada para o **simbolo inteiro** (F7.20, ADR-037).
///
/// Quando a faixa entregue corta um simbolo ao meio (`StructSym::clipped`), a
/// releitura volta com `from`/`to` estendidos ate os limites do simbolo - senao a
/// funcao sairia cortada e o modelo pediria a releitura outra vez.
///
/// `None` = nada a ampliar (todo simbolo da faixa ja cabe nela).
pub fn expand_range(key: &QueryKey, ans: &QueryAnswer) -> Option<(u32, u32)> {
    if ans.total_lines == 0 {
        return None;
    }
    let mut from = key.from;
    let mut to = key
        .to
        .unwrap_or(ans.total_lines)
        .min(ans.total_lines)
        .max(from);
    let mut changed = false;
    for s in &ans.symbols {
        if !s.clipped {
            continue;
        }
        if s.line >= 1 && s.line < from {
            from = s.line;
            changed = true;
        }
        if s.end_line > to {
            to = s.end_line.min(ans.total_lines);
            changed = true;
        }
    }
    if changed {
        Some((from, to))
    } else {
        None
    }
}

/// Caminho canonico: `/` e sem `./` na frente (o mesmo que o indice usa).
pub fn normalize_path(path: &str) -> String {
    path.trim()
        .replace('\\', "/")
        .trim_start_matches("./")
        .to_string()
}

fn key_of(path: &str, args: &Value) -> QueryKey {
    let from = args.get("offset").and_then(u64_of).unwrap_or(1).max(1) as u32;
    let to = args.get("limit").and_then(u64_of).map(|l| {
        from.saturating_add(l.min(u32::MAX as u64) as u32)
            .saturating_sub(1)
    });
    QueryKey {
        path: normalize_path(path),
        from,
        to,
    }
}

/// `limit`/`offset` chegam como numero; aceita string numerica por tolerancia.
fn u64_of(v: &Value) -> Option<u64> {
    v.as_u64()
        .or_else(|| v.as_str().and_then(|s| s.trim().parse().ok()))
}

/// Chaves que a chamada pediria ao indice.
///
/// So leitura de arquivo tem "faixa": `read_file` (um arquivo) e `read_files`
/// (varios, com o mesmo `limit`/`offset`). Qualquer outra ferramenta devolve vazio -
/// nao existe faixa de linhas num resultado de shell ou de busca.
pub fn keys_of(name: &str, args: &Value) -> Vec<QueryKey> {
    match name {
        "read_file" => match args.get("path").and_then(|v| v.as_str()) {
            Some(p) if !p.trim().is_empty() => vec![key_of(p, args)],
            _ => Vec::new(),
        },
        "read_files" => args
            .get("paths")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|v| v.as_str())
                    .filter(|p| !p.trim().is_empty())
                    .map(|p| key_of(p, args))
                    .collect()
            })
            .unwrap_or_default(),
        _ => Vec::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn faixa_de_leitura_usa_offset_e_limit() {
        let k = keys_of(
            "read_file",
            &json!({"path": "src/x.rs", "offset": 10, "limit": 5}),
        );
        assert_eq!(
            k,
            vec![QueryKey {
                path: "src/x.rs".into(),
                from: 10,
                to: Some(14)
            }]
        );
    }

    #[test]
    fn arquivo_inteiro_nao_tem_limite_superior() {
        let k = keys_of("read_file", &json!({"path": "src/x.rs"}));
        assert_eq!(
            k,
            vec![QueryKey {
                path: "src/x.rs".into(),
                from: 1,
                to: None
            }]
        );
    }

    #[test]
    fn read_files_gera_uma_chave_por_arquivo() {
        let k = keys_of(
            "read_files",
            &json!({"paths": ["a.rs", "b.py"], "limit": 40}),
        );
        assert_eq!(k.len(), 2, "{k:?}");
        assert_eq!(
            k[0],
            QueryKey {
                path: "a.rs".into(),
                from: 1,
                to: Some(40)
            }
        );
        assert_eq!(
            k[1],
            QueryKey {
                path: "b.py".into(),
                from: 1,
                to: Some(40)
            }
        );
    }

    #[test]
    fn outras_ferramentas_nao_tem_faixa() {
        assert!(keys_of("search_text", &json!({"pattern": "x", "path": "src"})).is_empty());
        assert!(keys_of("run_command", &json!({"command": "ls"})).is_empty());
        assert!(keys_of("read_file", &json!({})).is_empty());
    }

    #[test]
    fn faixa_vai_e_volta_em_vetor_de_u32() {
        let k = QueryKey {
            path: "./src/x.rs".into(),
            from: 10,
            to: Some(40),
        };
        let v = k.to_vec();
        assert_eq!(v, vec![10, 40]);
        assert_eq!(
            QueryKey::from_vec("src\\x.rs", &v),
            QueryKey {
                path: "src/x.rs".into(),
                ..k
            }
        );
        // `to = None` viaja como 0 e volta a ser None (nao "linha 0").
        let todo = QueryKey {
            path: "a.rs".into(),
            from: 1,
            to: None,
        };
        assert_eq!(todo.to_vec(), vec![1, 0]);
        assert_eq!(QueryKey::from_vec("a.rs", &todo.to_vec()).to, None);
    }

    #[test]
    fn caminho_e_normalizado() {
        let k = keys_of("read_file", &json!({"path": ".\\src\\x.rs"}));
        assert_eq!(k[0].path, "src/x.rs");
    }
}
