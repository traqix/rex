use rex_core::message::{Message, Role};

/// Quantos resultados de ferramenta ainda estão inteiros (não estigados).
pub fn live_tool_results(messages: &[Message]) -> usize {
    messages.iter().filter(|m| m.role == Role::Tool && !m.compacted).count()
}

/// Estiga resultados de ferramenta antigos até sobrar `keep_full`.
///
/// Devolve quantos resultados foram compactados nesta chamada (0 = nada a fazer).
/// Só age quando `live > keep_full + slack`.
pub fn compact_history(messages: &mut [Message], keep_full: usize, slack: usize) -> usize {
    let trigger = keep_full + slack;
    let live = live_tool_results(messages);
    if live <= trigger || live <= keep_full {
        return 0;
    }
    let to_drop = live - keep_full;
    let mut compacted = 0;
    for msg in messages.iter_mut() {
        if compacted >= to_drop {
            break;
        }
        if msg.role == Role::Tool && !msg.compacted {
            let chars = msg.content.chars().count();
            msg.content =
                format!("[resultado compactado - {chars} chars liberados] Releia apenas se precisar.");
            msg.compacted = true;
            compacted += 1;
        }
    }
    compacted
}

#[cfg(test)]
mod tests {
    use super::*;

    fn history(n: usize) -> Vec<Message> {
        let mut v = vec![Message::system("sys"), Message::user("pedido")];
        for i in 0..n {
            v.push(Message::assistant(String::new(), Vec::new()));
            v.push(Message::tool(format!("c{i}"), format!("resultado {i} ").repeat(10)));
        }
        v
    }

    #[test]
    fn abaixo_do_gatilho_nao_compacta() {
        let mut h = history(16);
        assert_eq!(compact_history(&mut h, 8, 8), 0);
        assert_eq!(live_tool_results(&h), 16);
    }

    #[test]
    fn acima_do_gatilho_sobra_keep_full() {
        let mut h = history(17);
        assert_eq!(compact_history(&mut h, 8, 8), 9);
        assert_eq!(live_tool_results(&h), 8);
        assert_eq!(compact_history(&mut h, 8, 8), 0);
    }

    #[test]
    fn resultado_compactado_avisa_que_existiu() {
        let mut h = history(20);
        compact_history(&mut h, 8, 8);
        let stubbed = h.iter().find(|m| m.role == Role::Tool && m.compacted).unwrap();
        assert!(stubbed.content.contains("compactado"));
        assert!(stubbed.tool_call_id.is_some());
    }
}
