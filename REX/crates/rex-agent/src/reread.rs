//! Releitura de faixa ja compactada (F7.20, ADR-037).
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
//! Zero LLM: a decisao e funcao dos argumentos e do indice em memoria.

use rex_budget::compaction::index_calls;
use rex_budget::summary::resolve_range;
use rex_core::message::{Message, Role, ToolCall};
use rex_core::structure::{expand_range, keys_of, QueryKey};
use rex_index::index::Index;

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
        let Some(id) = msg.tool_call_id.as_deref() else { continue };
        let Some((prev_name, prev_args)) = calls.get(id) else { continue };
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

#[cfg(test)]
mod tests {
    use super::*;

    fn chamada(id: &str, args: serde_json::Value) -> ToolCall {
        ToolCall { id: id.into(), name: "read_file".into(), args }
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
        assert!(matched(&msgs, &outra).is_none(), "argumento diferente e leitura nova");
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
}
