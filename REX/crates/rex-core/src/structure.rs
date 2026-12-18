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
    /// Nomes dos simbolos do projeto que este chama, **quando sao poucos** (ADR-043).
    ///
    /// Vazio quando nao chama ninguem **ou** quando passa de [`MAX_NAMED_ROLE`] -
    /// e entao o texto cai na contagem (`calls_out`). Lista completa ou nada: meia
    /// lista de chamadas e pior pista que o numero.
    pub callees: Vec<String>,
    /// Nomes dos simbolos que referenciam este, pelo mesmo criterio.
    ///
    /// Site de uso que nao cai dentro de simbolo nenhum (codigo de topo, `use`)
    /// tambem derruba para a contagem: a lista ficaria incompleta.
    pub callers: Vec<String>,
}

/// Teto de nomes citados no papel de um simbolo (ADR-043).
///
/// Acima disso o stub volta para a contagem: a linha estrutural tem teto de chars
/// (`MAX_STRUCT_CHARS` em `rex-budget`) e um hub com 20 chamadores estouraria o
/// resumo dos outros tres simbolos da faixa sozinho.
pub const MAX_NAMED_ROLE: usize = 4;

/// Um lado do papel em texto: nomes quando sao poucos, contagem quando nao (ADR-043).
///
/// `chama folha` / `usado por usa/usa2` / `chama 9`. `n == 0` -> vazio (o lado nao
/// aparece). `nomes.len() != n` protege contra lista dessincronizada (indice com
/// defeito): nesse caso a contagem e a verdade que sobra.
///
/// Mora aqui para o stub da compactacao (`rex-budget`) e o `--outline` da CLI
/// (`rex-cli`) escreverem o **mesmo** texto: eram duas copias que ja divergiam.
pub fn role_text(verbo: &str, n: u32, nomes: &[String]) -> String {
    if n == 0 {
        return String::new();
    }
    if nomes.is_empty() || nomes.len() as u32 != n {
        return format!("{verbo} {n}");
    }
    format!("{verbo} {}", nomes.join("/"))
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

/// `(offset, limit)` como vieram nos argumentos - `None` = nao informado.
///
/// Separado de [`QueryKey`] porque `read_files` pode ter faixa **por arquivo**
/// (F7.23, ADR-040): a entrada do arquivo sobrepoe a faixa comum do topo.
fn range_of(args: &Value) -> (Option<u32>, Option<u32>) {
    let from = args
        .get("offset")
        .and_then(u64_of)
        .map(|v| v.clamp(1, u32::MAX as u64) as u32);
    let limit = args
        .get("limit")
        .and_then(u64_of)
        .map(|v| v.min(u32::MAX as u64) as u32);
    (from, limit)
}

fn key_of(path: &str, args: &Value) -> QueryKey {
    let (from, limit) = range_of(args);
    let from = from.unwrap_or(1);
    let to = limit.map(|l| from.saturating_add(l).saturating_sub(1));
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

/// Quantas linhas `read_files` le por arquivo quando o modelo nao diz nada.
///
/// Mora aqui (e nao no `read_files`) porque a **ancora estrutural** e a leitura tem
/// de concordar sobre a faixa: `read_keys` (rex-core) fecha o `to` com este mesmo
/// numero. Duas fontes de verdade dariam stub dizendo 1-fim e leitura entregando 120.
pub const READ_FILES_DEFAULT_LIMIT: u32 = 120;

/// Faixas pedidas por `read_files` (F7.23, ADR-040).
///
/// `paths` aceita **duas formas**, e as duas convivem na mesma chamada:
///
/// - string: `"src/x.rs"` - usa a faixa comum do topo (`offset`/`limit`);
/// - objeto: `{"path": "src/x.rs", "offset": 10, "limit": 5}` - faixa propria
///   daquele arquivo (o que a leitura agrupada nao conseguia expressar).
///
/// O que a entrada nao declarar herda do topo: `offset` so na entrada e `limit` no
/// topo vale `from = offset` com o `limit` comum, e assim por diante. Entrada sem
/// `path` ou com caminho vazio e ignorada (nao vira faixa de lugar nenhum).
pub fn read_keys(args: &Value) -> Vec<QueryKey> {
    read_keys_indexed(args)
        .into_iter()
        .map(|(_, k)| k)
        .collect()
}

/// As mesmas faixas de [`read_keys`], **com a posicao da entrada** no array `paths`.
///
/// `read_keys` perde a posicao (entrada invalida e pulada, entao o indice do vetor de
/// saida nao e mais o do array). Quem precisa **reescrever** uma entrada especifica -
/// a ampliacao pos-compactacao (ADR-041) - usa esta: e a mesma traducao, com o indice
/// da entrada junto.
pub fn read_keys_indexed(args: &Value) -> Vec<(usize, QueryKey)> {
    let Some(arr) = args.get("paths").and_then(|v| v.as_array()) else {
        return Vec::new();
    };
    let (shared_from, shared_limit) = range_of(args);
    let mut out = Vec::with_capacity(arr.len());
    for (pos, item) in arr.iter().enumerate() {
        let (path, own) = match item {
            Value::String(p) => (p.as_str(), None),
            Value::Object(_) => match item.get("path").and_then(|v| v.as_str()) {
                Some(p) => (p, Some(item)),
                None => continue,
            },
            _ => continue,
        };
        if path.trim().is_empty() {
            continue;
        }
        let (own_from, own_limit) = own.map(range_of).unwrap_or((None, None));
        let from = own_from.or(shared_from).unwrap_or(1);
        let limit = own_limit
            .or(shared_limit)
            .or(Some(READ_FILES_DEFAULT_LIMIT));
        out.push((
            pos,
            QueryKey {
                path: normalize_path(path),
                from,
                to: limit.map(|l| from.saturating_add(l).saturating_sub(1)),
            },
        ));
    }
    out
}

/// Reescreve a faixa de **uma** entrada de `paths` (F7.24, ADR-041).
///
/// Entrada que era string vira objeto `{"path", "offset", "limit"}` (a unica forma de
/// expressar faixa por arquivo); entrada que ja era objeto ganha `offset`/`limit`
/// proprios, que vencem a faixa comum do topo. As demais entradas - e qualquer outro
/// campo dos argumentos - ficam exatamente como vieram.
///
/// `None` = `paths` nao existe, ou nao ha entrada naquela posicao (nada a reescrever).
pub fn with_entry_range(args: &Value, pos: usize, from: u32, to: u32) -> Option<Value> {
    let limit = to.saturating_sub(from).saturating_add(1);
    let mut out = args.clone();
    let arr = out.get_mut("paths")?.as_array_mut()?;
    let entry = arr.get_mut(pos)?;
    match entry {
        Value::String(p) => {
            let p = p.clone();
            *entry = serde_json::json!({
                "path": p,
                "offset": from,
                "limit": limit,
            });
        }
        Value::Object(map) => {
            map.insert("offset".to_string(), Value::from(from));
            map.insert("limit".to_string(), Value::from(limit));
        }
        _ => return None,
    }
    Some(out)
}

/// Chaves que a chamada pediria ao indice.
///
/// So leitura de arquivo tem "faixa": `read_file` (um arquivo) e `read_files`
/// (varios, cada um com a sua - ver [`read_keys`]). Qualquer outra ferramenta devolve
/// vazio - nao existe faixa de linhas num resultado de shell ou de busca.
pub fn keys_of(name: &str, args: &Value) -> Vec<QueryKey> {
    match name {
        "read_file" => match args.get("path").and_then(|v| v.as_str()) {
            Some(p) if !p.trim().is_empty() => vec![key_of(p, args)],
            _ => Vec::new(),
        },
        "read_files" => read_keys(args),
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

    // --- faixa por arquivo em read_files (F7.23, ADR-040) ------------------

    #[test]
    fn read_files_aceita_faixa_propria_por_arquivo() {
        let k = keys_of(
            "read_files",
            &json!({"paths": [
                {"path": "a.rs", "offset": 10, "limit": 5},
                "b.py"
            ], "limit": 40}),
        );
        assert_eq!(k.len(), 2, "{k:?}");
        assert_eq!(
            k[0],
            QueryKey {
                path: "a.rs".into(),
                from: 10,
                to: Some(14)
            }
        );
        // A string herda a faixa comum do topo.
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
    fn entrada_de_read_files_herda_so_o_que_nao_declarou() {
        let so_offset = keys_of(
            "read_files",
            &json!({"paths": [{"path": "a.rs", "offset": 20}], "limit": 10}),
        );
        assert_eq!(
            so_offset[0],
            QueryKey {
                path: "a.rs".into(),
                from: 20,
                to: Some(29)
            }
        );
        let so_limit = keys_of(
            "read_files",
            &json!({"paths": [{"path": "a.rs", "limit": 3}]}),
        );
        assert_eq!(
            so_limit[0],
            QueryKey {
                path: "a.rs".into(),
                from: 1,
                to: Some(3)
            }
        );
        // Faixa do arquivo vence a do topo (nao soma nem mistura).
        let vence = keys_of(
            "read_files",
            &json!({"paths": [{"path": "a.rs", "offset": 5, "limit": 2}], "offset": 100, "limit": 50}),
        );
        assert_eq!(
            vence[0],
            QueryKey {
                path: "a.rs".into(),
                from: 5,
                to: Some(6)
            }
        );
    }

    #[test]
    fn entrada_invalida_de_read_files_e_ignorada() {
        let k = keys_of(
            "read_files",
            &json!({"paths": [
                {"offset": 1},
                {"path": "   "},
                42,
                {"path": "ok.rs"}
            ]}),
        );
        assert_eq!(k.len(), 1, "{k:?}");
        assert_eq!(k[0].path, "ok.rs");
        // Sem `paths` (ou `paths` que nao e array): nada.
        assert!(keys_of("read_files", &json!({})).is_empty());
        assert!(keys_of("read_files", &json!({"paths": "a.rs"})).is_empty());
    }

    // --- reescrita da faixa de uma entrada (F7.24, ADR-041) ----------------

    #[test]
    fn read_keys_indexed_guarda_a_posicao_no_array() {
        // Entrada invalida no meio: a posicao da segunda valida e 2, nao 1.
        let k = read_keys_indexed(&json!({"paths": [{"offset": 1}, "a.rs", "b.rs"]}));
        assert_eq!(k.len(), 2, "{k:?}");
        assert_eq!(k[0].0, 1);
        assert_eq!(k[0].1.path, "a.rs");
        assert_eq!(k[1].0, 2);
        // `read_keys` continua sendo a mesma lista, sem posicao.
        let simples = read_keys(&json!({"paths": [{"offset": 1}, "a.rs", "b.rs"]}));
        assert_eq!(simples, vec![k[0].1.clone(), k[1].1.clone()]);
    }

    #[test]
    fn entrada_string_vira_objeto_ao_ganhar_faixa_propria() {
        let args = json!({"paths": ["a.rs", "b.rs"], "limit": 8});
        let novo = with_entry_range(&args, 1, 1, 12).expect("reescreve a entrada 1");
        let paths = novo.get("paths").and_then(|v| v.as_array()).unwrap();
        // A entrada 0 fica string (nao foi ampliada) e herda o `limit` do topo.
        assert_eq!(paths[0], json!("a.rs"));
        assert_eq!(paths[1], json!({"path": "b.rs", "offset": 1, "limit": 12}));
        assert_eq!(novo["limit"], 8, "o topo nao e tocado");
        // A traducao le de volta exatamente a faixa nova.
        let k = read_keys(&novo);
        assert_eq!(
            k,
            vec![
                QueryKey {
                    path: "a.rs".into(),
                    from: 1,
                    to: Some(8)
                },
                QueryKey {
                    path: "b.rs".into(),
                    from: 1,
                    to: Some(12)
                },
            ]
        );
    }

    #[test]
    fn entrada_objeto_ganha_offset_e_limit_proprios() {
        let args = json!({"paths": [{"path": "a.rs", "offset": 5, "limit": 2}], "limit": 50});
        let novo = with_entry_range(&args, 0, 1, 12).unwrap();
        let e = &novo["paths"][0];
        assert_eq!(e["offset"], 1, "a faixa ampliada vence a pedida");
        assert_eq!(e["limit"], 12);
        assert_eq!(e["path"], "a.rs");
        // Posicao/args que nao existem: nada a reescrever.
        assert!(with_entry_range(&args, 3, 1, 2).is_none());
        assert!(with_entry_range(&json!({"x": 1}), 0, 1, 2).is_none());
        assert!(with_entry_range(&json!({"paths": [42]}), 0, 1, 2).is_none());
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

    // --- um lado do papel em texto (F7.26, ADR-043) ------------------------

    #[test]
    fn role_text_usa_nomes_quando_sao_poucos() {
        let um = role_text("chama", 1, &["folha".to_string()]);
        assert_eq!(um, "chama folha");
        let dois = role_text("usado por", 2, &["usa".to_string(), "usa2".to_string()]);
        assert_eq!(dois, "usado por usa/usa2");
        // Zero de um lado nao vira texto nenhum (o lado nao aparece).
        assert_eq!(role_text("chama", 0, &[]), "");
    }

    #[test]
    fn role_text_cai_na_contagem_quando_lista_falta_ou_sobra() {
        // Lista vazia com n > 0 (acima do teto): a contagem e a verdade que sobra.
        assert_eq!(role_text("chama", 9, &[]), "chama 9");
        // Lista dessincronizada (indice com defeito): nao inventa nomes pela metade.
        assert_eq!(
            role_text("chama", 3, &["a".to_string(), "b".to_string()]),
            "chama 3"
        );
        assert_eq!(
            role_text("usado por", 1, &["a".to_string(), "b".to_string()]),
            "usado por 1"
        );
    }
}
