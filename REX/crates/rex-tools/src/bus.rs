//! Ferramentas do canal da equipe: `send_message` e `read_messages` (ADR-027).
//!
//! Elas so existem quando o agente tem `Member` no `ToolContext` — fora de uma equipe
//! o despacho nem as oferece ao modelo (ver `specs::tool_specs_for`).

use rex_core::{MessageKind, ALL};

use crate::registry::{ToolContext, ToolOutput};

/// Teto de caracteres de uma mensagem no canal.
pub const MAX_MESSAGE_CHARS: usize = 4_000;

/// `send_message`: manda para um, para alguns ou para todos (`["*"]`).
pub fn send(ctx: &ToolContext, args: &serde_json::Value) -> ToolOutput {
    let Some(member) = &ctx.member else {
        return ToolOutput::failure(
            "send_message",
            "canal indisponivel: agente fora de uma equipe",
        );
    };
    let content = args
        .get("content")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    if content.is_empty() {
        return ToolOutput::failure("send_message", "argumento 'content' obrigatorio");
    }
    if content.chars().count() > MAX_MESSAGE_CHARS {
        return ToolOutput::failure(
            "send_message",
            format!("mensagem acima de {MAX_MESSAGE_CHARS} chars; resuma"),
        );
    }
    // `to` aceita lista (`["revisor"]`), `["*"]`, texto solto (`"revisor,qa"`) ou ausente
    // (= todos). O modelo erra a forma; o canal nao deve punir isso com um erro seco.
    let to: Vec<String> = match args.get("to") {
        Some(serde_json::Value::Array(items)) => items
            .iter()
            .filter_map(|v| v.as_str().map(|s| s.trim().to_string()))
            .collect(),
        Some(serde_json::Value::String(s)) => s
            .split(',')
            .map(|p| p.trim().to_string())
            .filter(|p| !p.is_empty())
            .collect(),
        _ => vec![ALL.to_string()],
    };
    let kind = MessageKind::parse(args.get("kind").and_then(|v| v.as_str()).unwrap_or("note"));
    match member.bus.send(&member.name, &to, kind, content) {
        Ok(m) => ToolOutput {
            content: format!(
                "mensagem #{} enviada para: {} ({} chars, tipo {})",
                m.id,
                m.recipients.join(", "),
                m.content.chars().count(),
                m.kind.as_str()
            ),
            // Mandar mensagem NAO muda o disco: nao conta como acao para a maratona.
            novelty: true,
            action: false,
            ..Default::default()
        },
        Err(e) => ToolOutput::failure("send_message", e),
    }
}

/// `read_messages`: entrega o que chegou para este agente e avanca o cursor.
/// O resultado carrega o **tipo** da mensagem — o handoff se distingue do recado.
pub fn read(ctx: &ToolContext, _args: &serde_json::Value) -> ToolOutput {
    let Some(member) = &ctx.member else {
        return ToolOutput::failure(
            "read_messages",
            "canal indisponivel: agente fora de uma equipe",
        );
    };
    match member.bus.drain(&member.name) {
        Ok(pending) if pending.is_empty() => ToolOutput {
            content: "nenhuma mensagem nova".to_string(),
            novelty: false,
            ..Default::default()
        },
        Ok(pending) => {
            // O **tipo** vem junto: `handoff` e `ask` pedem acao, `note` e so recado.
            let text = pending
                .iter()
                .map(|m| {
                    format!(
                        "[#{} {} ({})] {}",
                        m.id,
                        m.sender,
                        m.kind.as_str(),
                        m.content
                    )
                })
                .collect::<Vec<_>>()
                .join("\n");
            ToolOutput {
                content: truncate(&text, ctx.cfg.max_result_chars),
                novelty: true,
                ..Default::default()
            }
        }
        Err(e) => ToolOutput::failure("read_messages", e),
    }
}

fn truncate(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        return text.to_string();
    }
    let cut: String = text.chars().take(max).collect();
    format!("{cut}\n[cortado em {max} chars]")
}

#[cfg(test)]
mod tests {
    use super::*;
    use rex_core::{Bus, Member, RexConfig};
    use std::sync::Arc;

    fn ctx(name: &str, bus: Arc<Bus>) -> ToolContext {
        let cfg = RexConfig::default();
        ToolContext::new(cfg, rex_web::default_fetcher(), Arc::new(crate::StdShell))
            .with_member(Member::new(name, bus))
    }

    fn bus() -> Arc<Bus> {
        Arc::new(Bus::new(["dev", "revisor"]))
    }

    #[test]
    fn envia_para_um_e_para_todos() {
        let bus = bus();
        let c = ctx("dev", Arc::clone(&bus));
        let out = send(&c, &serde_json::json!({"to": ["revisor"], "content": "oi"}));
        assert!(
            out.content.contains("mensagem #1 enviada para: revisor"),
            "{}",
            out.content
        );
        let out = send(
            &c,
            &serde_json::json!({"to": ["*"], "content": "para todos"}),
        );
        assert!(
            out.content.contains("enviada para: revisor"),
            "{}",
            out.content
        );
        // `dev` nao recebe a propria mensagem coletiva.
        assert!(bus.inbox("dev").unwrap().is_empty());
        assert_eq!(bus.inbox("revisor").unwrap().len(), 2);
    }

    #[test]
    fn to_ausente_vale_para_todos_e_texto_com_virgula_e_aceito() {
        let bus = bus();
        let c = ctx("dev", Arc::clone(&bus));
        let out = send(&c, &serde_json::json!({"content": "sem to"}));
        assert!(out.content.contains("revisor"), "{}", out.content);

        let bus2 = Arc::new(Bus::new(["dev", "a", "b"]));
        let c2 = ctx("dev", Arc::clone(&bus2));
        let out = send(&c2, &serde_json::json!({"to": "a, b", "content": "dois"}));
        assert!(out.content.contains("a, b"), "{}", out.content);
    }

    #[test]
    fn destinatario_desconhecido_vira_texto_e_nao_panico() {
        let bus = bus();
        let c = ctx("dev", Arc::clone(&bus));
        let out = send(&c, &serde_json::json!({"to": ["ninguem"], "content": "x"}));
        assert!(
            out.content.contains("send_message falhou"),
            "{}",
            out.content
        );
        assert!(out.content.contains("desconhecido"), "{}", out.content);
        assert!(bus.history().is_empty());
    }

    #[test]
    fn mensagem_vazia_e_recusada() {
        let c = ctx("dev", bus());
        let out = send(&c, &serde_json::json!({"to": ["*"], "content": "   "}));
        assert!(
            out.content.contains("'content' obrigatorio"),
            "{}",
            out.content
        );
    }

    #[test]
    fn mensagem_gigante_e_recusada_com_instrucao() {
        let c = ctx("dev", bus());
        let grande = "x".repeat(MAX_MESSAGE_CHARS + 10);
        let out = send(&c, &serde_json::json!({"to": ["*"], "content": grande}));
        assert!(out.content.contains("resuma"), "{}", out.content);
    }

    #[test]
    fn ler_entrega_o_que_chegou_e_depois_diz_que_nao_ha_nada() {
        let bus = bus();
        let do_dev = ctx("dev", Arc::clone(&bus));
        let do_revisor = ctx("revisor", Arc::clone(&bus));
        send(
            &do_dev,
            &serde_json::json!({"to": ["revisor"], "content": "implementei X"}),
        );

        let lido = read(&do_revisor, &serde_json::json!({}));
        assert!(lido.content.contains("implementei X"), "{}", lido.content);
        assert!(lido.content.contains("dev"), "{}", lido.content);
        assert!(lido.novelty);

        let vazio = read(&do_revisor, &serde_json::json!({}));
        assert_eq!(vazio.content, "nenhuma mensagem nova");
        assert!(!vazio.novelty, "ler o vazio nao e novidade");
    }

    #[test]
    fn tipo_handoff_aparece_no_resultado() {
        let bus = bus();
        let do_dev = ctx("dev", Arc::clone(&bus));
        let do_revisor = ctx("revisor", Arc::clone(&bus));
        let out = send(
            &do_dev,
            &serde_json::json!({"to": ["revisor"], "kind": "handoff", "content": "revise"}),
        );
        assert!(out.content.contains("tipo handoff"), "{}", out.content);
        let lido = read(&do_revisor, &serde_json::json!({}));
        assert!(lido.content.contains("handoff"), "{}", lido.content);
    }

    #[test]
    fn mandar_mensagem_nao_conta_como_acao() {
        let c = ctx("dev", bus());
        let out = send(&c, &serde_json::json!({"content": "oi"}));
        assert!(
            !out.action,
            "mensagem nao muda o disco: nao zera a maratona de leitura"
        );
    }

    #[test]
    fn fora_de_uma_equipe_as_ferramentas_respondem_indisponivel() {
        let cfg = RexConfig::default();
        let solitario =
            ToolContext::new(cfg, rex_web::default_fetcher(), Arc::new(crate::StdShell));
        assert!(send(&solitario, &serde_json::json!({"content": "x"}))
            .content
            .contains("indisponivel"));
        assert!(read(&solitario, &serde_json::json!({}))
            .content
            .contains("indisponivel"));
    }
}
