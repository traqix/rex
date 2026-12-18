use rex_core::message::{Message, Role};
use rex_core::structure::{keys_of, QueryAnswer, QueryKey};

/// O que a compactacao pergunta ao indice para ancorar por simbolo (ADR-036).
pub trait Structure {
    fn answer(&self, key: &QueryKey) -> QueryAnswer;
}

/// Sem indice disponivel: o stub fica so com as ancoras lexicais (ADR-021).
pub struct NoStructure;

impl Structure for NoStructure {
    fn answer(&self, _key: &QueryKey) -> QueryAnswer {
        QueryAnswer::default()
    }
}

impl<F> Structure for F
where
    F: Fn(&QueryKey) -> QueryAnswer,
{
    fn answer(&self, key: &QueryKey) -> QueryAnswer {
        (self)(key)
    }
}

/// Chamadas do turno indexadas por `tool_call_id`: `(nome, argumentos)`.
///
/// E daqui que sai o resumo `nome(args)` gravado no stub da compactacao. As chaves e
/// os argumentos sao **copiados** (nao emprestados): a compactacao itera `messages`
/// mutavelmente e um emprestimo para dentro do vetor nao sobreviveria ao `&mut`.
pub type Calls = std::collections::BTreeMap<String, (String, serde_json::Value)>;

/// Indexa as `tool_calls` das mensagens `assistant` — a chamada que produziu cada
/// resultado mora ali, nao na mensagem `tool`.
pub fn index_calls(messages: &[Message]) -> Calls {
    let mut out: Calls = std::collections::BTreeMap::new();
    for msg in messages {
        for call in &msg.tool_calls {
            out.insert(call.id.clone(), (call.name.clone(), call.args.clone()));
        }
    }
    out
}

/// O que uma compactacao fez: quantos resultados estigados e quantas linhas-ancora
/// sobreviveram nos stubs (metrica observavel, ADR-021).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Compaction {
    pub dropped: usize,
    pub anchor_lines: usize,
    /// Linhas estruturais (simbolos do indice, ADR-036).
    pub structural_lines: usize,
}

/// Quantos resultados de ferramenta ainda estão inteiros (não estigados).
pub fn live_tool_results(messages: &[Message]) -> usize {
    messages
        .iter()
        .filter(|m| m.role == Role::Tool && !m.compacted)
        .count()
}

/// Estiga resultados de ferramenta antigos até sobrar `keep_full`.
///
/// Só age quando `live > keep_full + slack`. Cada resultado estigado vira um stub com
/// o resumo da chamada (`nome(args)`) e as **linhas-ancora** do texto (F7.8, ADR-021):
/// o texto inteiro sai, a pista (erro, `arquivo:linha`, `exit=`) fica.
pub fn compact_history(messages: &mut [Message], keep_full: usize, slack: usize) -> Compaction {
    compact_history_with(messages, keep_full, slack, &NoStructure)
}

/// Mesma compactacao, agora consultando o **indice** para ancorar por simbolo: a linha
/// estrutural diz quais simbolos o indice conhece na faixa de linhas entregue
/// (F7.19, ADR-036), entao a releitura pede `offset`/`limit` certo.
pub fn compact_history_with<S: Structure + ?Sized>(
    messages: &mut [Message],
    keep_full: usize,
    slack: usize,
    structure: &S,
) -> Compaction {
    let trigger = keep_full + slack;
    let live = live_tool_results(messages);
    if live <= trigger || live <= keep_full {
        return Compaction::default();
    }
    let to_drop = live - keep_full;
    let calls = index_calls(messages);
    let mut out = Compaction::default();
    for msg in messages.iter_mut() {
        if out.dropped >= to_drop {
            break;
        }
        if msg.role == Role::Tool && !msg.compacted {
            let chars = msg.content.chars().count();
            let lines = crate::summary::anchors(&msg.content);
            let found = msg
                .tool_call_id
                .as_deref()
                .and_then(|id| calls.get(id))
                .map(|(n, a)| (n.as_str(), a));
            // Ancora estrutural: so leitura de arquivo tem faixa de linhas.
            let structural: Vec<String> = found
                .map(|(name, args)| {
                    keys_of(name, args)
                        .iter()
                        .filter_map(|k| crate::summary::structural_line(k, &structure.answer(k)))
                        .collect()
                })
                .unwrap_or_default();
            msg.content = crate::summary::stub(found, chars, &lines, &structural);
            msg.compacted = true;
            out.dropped += 1;
            out.anchor_lines += lines.len();
            out.structural_lines += structural.len();
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn history(n: usize) -> Vec<Message> {
        let mut v = vec![Message::system("sys"), Message::user("pedido")];
        for i in 0..n {
            v.push(Message::assistant(String::new(), Vec::new()));
            v.push(Message::tool(
                format!("c{i}"),
                format!("resultado {i} ").repeat(10),
            ));
        }
        v
    }

    #[test]
    fn abaixo_do_gatilho_nao_compacta() {
        let mut h = history(16);
        assert_eq!(compact_history(&mut h, 8, 8).dropped, 0);
        assert_eq!(live_tool_results(&h), 16);
    }

    #[test]
    fn acima_do_gatilho_sobra_keep_full() {
        let mut h = history(17);
        assert_eq!(compact_history(&mut h, 8, 8).dropped, 9);
        assert_eq!(live_tool_results(&h), 8);
        assert_eq!(compact_history(&mut h, 8, 8).dropped, 0);
    }

    #[test]
    fn resultado_compactado_avisa_que_existiu() {
        let mut h = history(20);
        compact_history(&mut h, 8, 8);
        let stubbed = h
            .iter()
            .find(|m| m.role == Role::Tool && m.compacted)
            .unwrap();
        assert!(stubbed.content.contains("compactado"));
        assert!(stubbed.tool_call_id.is_some());
    }

    /// O stub herda a chamada (`nome(args)`): o modelo sabe *de onde* veio o resultado.
    #[test]
    fn stub_herda_nome_e_argumentos_da_chamada() {
        // A busca e a chamada MAIS ANTIGA: a compactacao estiga do inicio para o fim,
        // entao e ela que tem de virar stub (o resultado mais novo fica vivo).
        let mut h = vec![Message::system("sys"), Message::user("pedido")];
        let args = serde_json::json!({"pattern": "retry_after", "path": "crates"});
        let call = rex_core::ToolCall {
            id: "busca1".to_string(),
            name: "search_text".to_string(),
            args: args.clone(),
        };
        h.push(Message::assistant(String::new(), vec![call]));
        h.push(Message::tool(
            "busca1",
            "crates/rex-llm/src/retry.rs:12: let retry_after = 5;\n".repeat(4),
        ));
        for i in 0..16 {
            h.push(Message::assistant(String::new(), Vec::new()));
            h.push(Message::tool(
                format!("c{i}"),
                format!("resultado {i} ").repeat(10),
            ));
        }

        let comp = compact_history(&mut h, 8, 8);
        assert!(comp.dropped > 0, "{comp:?}");
        assert!(comp.anchor_lines > 0, "ancoras tem de sobreviver: {comp:?}");

        let stubbed = h
            .iter()
            .find(|m| m.role == Role::Tool && m.tool_call_id.as_deref() == Some("busca1"))
            .unwrap();
        assert!(stubbed.compacted);
        assert!(
            stubbed.content.contains("search_text(") && stubbed.content.contains("retry_after"),
            "o stub tem de carregar a chamada: {}",
            stubbed.content
        );
        assert!(
            stubbed.content.contains("crates/rex-llm/src/retry.rs:12:"),
            "a linha-ancora tem de sobreviver: {}",
            stubbed.content
        );
    }
}
