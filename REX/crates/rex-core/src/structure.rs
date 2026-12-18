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

/// Caminho canonico: `/` e sem `./` na frente (o mesmo que o indice usa).
pub fn normalize_path(path: &str) -> String {
    path.trim().replace('\\', "/").trim_start_matches("./").to_string()
}

fn key_of(path: &str, args: &Value) -> QueryKey {
    let from = args.get("offset").and_then(u64_of).unwrap_or(1).max(1) as u32;
    let to = args
        .get("limit")
        .and_then(u64_of)
        .map(|l| from.saturating_add(l.min(u32::MAX as u64) as u32).saturating_sub(1));
    QueryKey { path: normalize_path(path), from, to }
}

/// `limit`/`offset` chegam como numero; aceita string numerica por tolerancia.
fn u64_of(v: &Value) -> Option<u64> {
    v.as_u64().or_else(|| v.as_str().and_then(|s| s.trim().parse().ok()))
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
        let k = keys_of("read_file", &json!({"path": "src/x.rs", "offset": 10, "limit": 5}));
        assert_eq!(
            k,
            vec![QueryKey { path: "src/x.rs".into(), from: 10, to: Some(14) }]
        );
    }

    #[test]
    fn arquivo_inteiro_nao_tem_limite_superior() {
        let k = keys_of("read_file", &json!({"path": "src/x.rs"}));
        assert_eq!(k, vec![QueryKey { path: "src/x.rs".into(), from: 1, to: None }]);
    }

    #[test]
    fn read_files_gera_uma_chave_por_arquivo() {
        let k = keys_of("read_files", &json!({"paths": ["a.rs", "b.py"], "limit": 40}));
        assert_eq!(k.len(), 2, "{k:?}");
        assert_eq!(k[0], QueryKey { path: "a.rs".into(), from: 1, to: Some(40) });
        assert_eq!(k[1], QueryKey { path: "b.py".into(), from: 1, to: Some(40) });
    }

    #[test]
    fn outras_ferramentas_nao_tem_faixa() {
        assert!(keys_of("search_text", &json!({"pattern": "x", "path": "src"})).is_empty());
        assert!(keys_of("run_command", &json!({"command": "ls"}))
            .is_empty());
        assert!(keys_of("read_file", &json!({})).is_empty());
    }

    #[test]
    fn caminho_e_normalizado() {
        let k = keys_of("read_file", &json!({"path": ".\\src\\x.rs"}));
        assert_eq!(k[0].path, "src/x.rs");
    }
}
