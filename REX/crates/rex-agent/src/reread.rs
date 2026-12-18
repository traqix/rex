//! Releitura de faixa ja compactada (F7.20/F7.21, ADR-037/ADR-038).
//!
//! A compactacao (ADR-021) estiga o resultado antigo: o texto inteiro sai e fica o
//! stub. O grant daquela faixa vai com ele, entao reler volta a ser permitido - mas
//! reler a MESMA faixa gastaria a janela inteira outra vez, e a compactacao viraria
//! ping-pong.
//!
//! Aqui o chassi reconhece a repeticao **por argumento** (nao por heuristica de
//! texto): mesma ferramenta + mesmos argumentos de uma chamada estigada. Nesse caso
//! o indice diz quais simbolos havia na faixa entregue e a faixa e **ampliada ate o
//! simbolo inteiro** - o modelo recebe a funcao completa, e nao um pedaco cortado
//! que o obrigaria a pedir de novo.
//!
//! A mesma resolucao vale para `read_file` **dentro de um `batch`** (F7.21): os
//! argumentos do item sao reescritos ali mesmo, sem tocar na ordem das ondas. Item
//! que declara `depends_on` fica de fora de proposito - ele pode ser lido depois de
//! uma escrita da mesma leva, e ampliar a faixa ali entregaria a versao antiga.
//!
//! Zero LLM: a decisao e funcao dos argumentos e do indice em memoria.

use rex_budget::compaction::index_calls;
use rex_budget::summary::resolve_range;
use rex_core::message::{Message, Role, ToolCall};
use rex_core::structure::{expand_range, keys_of, QueryAnswer, QueryKey};
use rex_index::index::Index;

/// Faixa ampliada de uma releitura: argumentos prontos + o que foi pedido antes.
#[derive(Debug, Clone)]
pub struct Widen {
    /// Argumentos da chamada com `offset`/`limit` reescritos para o simbolo inteiro.
    pub args: serde_json::Value,
    pub from: u32,
    pub to: u32,
    /// Comeco pedido pelo modelo.
    pub pedido_from: u32,
    /// Fim pedido pelo modelo (`None` = sem `limit`, ia ate o fim do arquivo).
    pub pedido_to: Option<u32>,
}

impl Widen {
    /// Linhas a mais entregues na ampliacao.
    ///
    /// Zero quando a faixa pedida nao tinha fim explicito: sem `limit` a chamada ja
    /// ia ate o fim do arquivo, entao nao ha "linha a mais" a contabilizar.
    pub fn extra_lines(&self) -> u32 {
        let Some(pedido_to) = self.pedido_to else {
            return 0;
        };
        let antes = pedido_to.saturating_sub(self.pedido_from).saturating_add(1);
        let depois = self.to.saturating_sub(self.from).saturating_add(1);
        depois.saturating_sub(antes)
    }
}

/// `call` repete (mesma ferramenta, mesmos argumentos) uma chamada cujo resultado foi
/// estigado pela compactacao? Devolve a faixa que ela pediu.
///
/// Regras:
/// - so `read_file`/`read_files` tem faixa (via [`keys_of`]);
/// - a comparacao de argumentos e a canonica de [`resolve_range`] - ordem de chaves
///   nao conta;
/// - a chamada original precisa estar entre as `tool` com `compacted == true`: se o
///   resultado ainda esta vivo, quem barra a releitura e o gate de cobertura, nao
///   esta funcao.
pub fn matched(messages: &[Message], call: &ToolCall) -> Option<QueryKey> {
    let keys = keys_of(&call.name, &call.args);
    let base = keys.into_iter().next()?;
    let calls = index_calls(messages);
    for msg in messages {
        if msg.role != Role::Tool || !msg.compacted {
            continue;
        }
        let Some(id) = msg.tool_call_id.as_deref() else {
            continue;
        };
        let Some((prev_name, prev_args)) = calls.get(id) else {
            continue;
        };
        if let Some(v) = resolve_range(prev_name, prev_args, &call.name, &call.args) {
            return Some(QueryKey::from_vec(&base.path, &v));
        }
    }
    None
}

/// Pergunta ao indice e amplia a faixa ate o simbolo inteiro.
///
/// `None` = o indice nao conhece o arquivo, ou nada estava cortado (a faixa pedida
/// ja e a faixa certa, e a releitura segue normal).
pub fn widen(index: &Index, key: &QueryKey) -> Option<(u32, u32)> {
    let ans = rex_index::structure::answer(index, key);
    expand_range(key, &ans)
}

/// Nucleo comum: reconhece a releitura e devolve os argumentos ja ampliados.
///
/// `ask` e o indice por tras de uma funcao - em producao e o `IndexHandle` sob lock,
/// nos testes e uma resposta fixa (nao precisa de arquivo em disco).
fn widen_from(
    messages: &[Message],
    name: &str,
    args: &serde_json::Value,
    ask: &dyn Fn(&QueryKey) -> QueryAnswer,
) -> Option<Widen> {
    let sonda = ToolCall {
        id: String::new(),
        name: name.to_string(),
        args: args.clone(),
    };
    let key = matched(messages, &sonda)?;
    let ans = ask(&key);
    let (from, to) = expand_range(&key, &ans)?;
    let mut out = args.clone();
    let obj = out.as_object_mut()?;
    obj.insert("offset".into(), serde_json::Value::from(from));
    obj.insert(
        "limit".into(),
        serde_json::Value::from(to.saturating_sub(from).saturating_add(1)),
    );
    Some(Widen {
        args: out,
        from,
        to,
        pedido_from: key.from,
        pedido_to: key.to,
    })
}

/// Releitura de uma chamada de topo (`read_file` direto).
pub fn widen_call(
    messages: &[Message],
    call: &ToolCall,
    ask: &dyn Fn(&QueryKey) -> QueryAnswer,
) -> Option<Widen> {
    widen_from(messages, &call.name, &call.args, ask)
}

/// Releitura de `read_file` **dentro de um `batch`** (F7.21, ADR-038).
///
/// Reescreve o `args` de cada item que (a) e `read_file`, (b) nao declara
/// `depends_on` e (c) repete os argumentos de uma leitura estigada. O resto do batch
/// fica exatamente como veio: ids, ordem, ondas e os demais itens nao sao tocados.
///
/// Devolve `(args_novos, quantos, linhas_a_mais)`. `quantos == 0` => os argumentos
/// originais voltam intactos e o batch roda como sempre rodou.
pub fn widen_batch(
    messages: &[Message],
    args: &serde_json::Value,
    ask: &dyn Fn(&QueryKey) -> QueryAnswer,
) -> (serde_json::Value, u32, u32) {
    let Some(calls) = args.get("calls").and_then(|v| v.as_array()) else {
        return (args.clone(), 0, 0);
    };
    let mut novos: Vec<serde_json::Value> = Vec::with_capacity(calls.len());
    let mut quantos = 0u32;
    let mut extra = 0u32;
    for item in calls {
        let tool = item.get("tool").and_then(|v| v.as_str()).unwrap_or("");
        let item_args = item
            .get("args")
            .cloned()
            .unwrap_or_else(|| serde_json::json!({}));
        let tem_dep = item
            .get("depends_on")
            .and_then(|v| v.as_array())
            .map(|a| !a.is_empty())
            .unwrap_or(false);
        if tool == "read_file" && !tem_dep {
            if let Some(w) = widen_from(messages, tool, &item_args, ask) {
                // Contabiliza antes de mover `w.args` para dentro do item.
                let linhas = w.extra_lines();
                let mut it = item.clone();
                if let Some(o) = it.as_object_mut() {
                    o.insert("args".into(), w.args);
                }
                quantos += 1;
                extra = extra.saturating_add(linhas);
                novos.push(it);
                continue;
            }
        }
        novos.push(item.clone());
    }
    if quantos == 0 {
        return (args.clone(), 0, 0);
    }
    let mut out = args.clone();
    if let Some(o) = out.as_object_mut() {
        o.insert("calls".into(), serde_json::Value::Array(novos));
    }
    (out, quantos, extra)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rex_core::structure::StructSym;

    fn chamada(id: &str, args: serde_json::Value) -> ToolCall {
        ToolCall {
            id: id.into(),
            name: "read_file".into(),
            args,
        }
    }

    /// Conversa com uma chamada de leitura ja estigada pela compactacao.
    fn conversa(com_compactado: bool) -> Vec<Message> {
        let call = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 30}));
        let mut user = Message::assistant(String::new(), vec![call]);
        user.role = Role::Assistant;
        let mut tool = Message::tool("c1", "[resultado compactado]");
        tool.compacted = com_compactado;
        vec![user, tool]
    }

    /// Arquivo de 12 linhas cuja unica funcao (1-12) a faixa 1-8 corta ao meio.
    fn resposta_cortada() -> QueryAnswer {
        QueryAnswer {
            symbols: vec![StructSym {
                name: "longa".into(),
                kind: "function".into(),
                line: 1,
                end_line: 12,
                clipped: true,
                calls_out: 0,
                called_by: 0,
            }],
            total_lines: 12,
            lang: "rust".into(),
        }
    }

    fn ask_cortado() -> impl Fn(&QueryKey) -> QueryAnswer {
        |_| resposta_cortada()
    }

    #[test]
    fn releitura_da_mesma_faixa_e_reconhecida_mesmo_com_chaves_trocadas() {
        let msgs = conversa(true);
        // Mesma chamada, chaves em ordem diferente: e a mesma faixa.
        let repetida = chamada("c2", serde_json::json!({"limit": 30, "path": "src/x.rs"}));
        let key = matched(&msgs, &repetida).expect("reconhece a repeticao");
        assert_eq!(key.path, "src/x.rs");
        assert_eq!((key.from, key.to), (1, Some(30)));
    }

    #[test]
    fn faixa_diferente_nao_e_releitura() {
        let msgs = conversa(true);
        let outra = chamada("c2", serde_json::json!({"path": "src/x.rs", "limit": 10}));
        assert!(
            matched(&msgs, &outra).is_none(),
            "argumento diferente e leitura nova"
        );
    }

    #[test]
    fn resultado_vivo_nao_e_releitura_de_estigado() {
        // Sem `compacted`, quem decide e o gate de cobertura - nao esta funcao.
        let msgs = conversa(false);
        let repetida = chamada("c2", serde_json::json!({"path": "src/x.rs", "limit": 30}));
        assert!(matched(&msgs, &repetida).is_none());
    }

    #[test]
    fn ferramenta_sem_faixa_de_linhas_nunca_casa() {
        let msgs = conversa(true);
        let busca = ToolCall {
            id: "c2".into(),
            name: "search_text".into(),
            args: serde_json::json!({"pattern": "x"}),
        };
        assert!(matched(&msgs, &busca).is_none());
    }

    #[test]
    fn releitura_de_topo_vem_com_a_faixa_ampliada() {
        // Estigado: `limit: 8` na faixa 1-8 de um arquivo cuja funcao vai ate 12.
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 8}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let pedido = chamada("c2", serde_json::json!({"path": "src/x.rs", "limit": 8}));
        let w = widen_call(&msgs, &pedido, &ask_cortado()).expect("amplia");
        assert_eq!((w.from, w.to), (1, 12));
        assert_eq!(w.args.get("offset").and_then(|v| v.as_u64()), Some(1));
        assert_eq!(w.args.get("limit").and_then(|v| v.as_u64()), Some(12));
        // 1-12 em vez de 1-8: quatro linhas a mais.
        assert_eq!(w.extra_lines(), 4, "{w:?}");
    }

    #[test]
    fn faixa_que_ja_cabe_no_simbolo_nao_volta_ampliada() {
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 12}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let pedido = chamada("c2", serde_json::json!({"path": "src/x.rs", "limit": 12}));
        assert!(widen_call(&msgs, &pedido, &ask_cortado()).is_none());
    }

    #[test]
    fn read_file_dentro_do_batch_e_ampliado() {
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 8}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let args = serde_json::json!({"calls": [
            {"id": "a", "tool": "read_file", "args": {"path": "src/x.rs", "limit": 8}},
            {"id": "b", "tool": "list_files", "args": {"path": "src"}}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!((quantos, extra), (1, 4), "{novos}");
        let calls = novos.get("calls").and_then(|v| v.as_array()).unwrap();
        assert_eq!(calls[0]["args"]["offset"], 1);
        assert_eq!(
            calls[0]["args"]["limit"], 12,
            "faixa ampliada ate o fim da funcao"
        );
        assert_eq!(calls[0]["id"], "a", "id preservado");
        // O outro item fica exatamente como veio.
        assert_eq!(calls[1]["tool"], "list_files");
        assert_eq!(calls[1]["args"]["path"], "src");
    }

    #[test]
    fn item_do_batch_com_dependencia_nao_e_reescrito() {
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 8}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let args = serde_json::json!({"calls": [
            {"id": "w", "tool": "write_file", "args": {"path": "src/x.rs", "content": "novo"}},
            {"id": "r", "tool": "read_file", "args": {"path": "src/x.rs", "limit": 8},
             "depends_on": ["w"]}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!(
            (quantos, extra),
            (0, 0),
            "quem depende de escrita nao e ampliado"
        );
        assert_eq!(novos, args, "argumentos intactos quando nada foi reescrito");
    }

    #[test]
    fn batch_sem_releitura_estigada_volta_intacto() {
        let msgs = conversa(true);
        let args = serde_json::json!({"calls": [
            {"id": "a", "tool": "read_file", "args": {"path": "outro.rs", "limit": 8}}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!((quantos, extra), (0, 0));
        assert_eq!(novos, args);
    }
}
