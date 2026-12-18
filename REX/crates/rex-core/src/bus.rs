//! Canal de mensagens entre agentes de uma equipe (o `bus.py` do harness Python).
//!
//! Entregas sao resolvidas **no envio**: `"*"` vira a lista explicita de todos os
//! participantes (menos o remetente). Cada participante tem o proprio cursor de
//! leitura, entao ler nao rouba a mensagem do colega.
//!
//! Diferenca deliberada em relacao ao harness Python: a mensagem carrega `kind`
//! (`note`/`handoff`/`ask`/`done`) — o *handoff tipado* do item 8 do PLANO.

use std::collections::BTreeMap;
use std::fmt;
use std::sync::{Arc, Mutex};

/// Destinatario coletivo: todos os participantes, menos quem envia.
pub const ALL: &str = "*";

/// Erro previsto do canal. Vira texto de ferramenta para o agente, nunca panico.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChannelError(pub String);

impl fmt::Display for ChannelError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for ChannelError {}

/// Tipo da mensagem: o que o remetente quer do destinatario.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MessageKind {
    /// Recado solto (o caso geral).
    #[default]
    Note,
    /// Passa a tarefa: o destinatario deve agir.
    Handoff,
    /// Pergunta: espera resposta.
    Ask,
    /// "Minha parte terminou."
    Done,
}

impl MessageKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Note => "note",
            Self::Handoff => "handoff",
            Self::Ask => "ask",
            Self::Done => "done",
        }
    }

    /// Texto vindo do modelo -> tipo. Desconhecido cai em `Note`: o canal nunca
    /// rejeita a mensagem por causa do rotulo.
    pub fn parse(text: &str) -> Self {
        match text.trim().to_ascii_lowercase().as_str() {
            "handoff" | "passando" | "passe" => Self::Handoff,
            "ask" | "pergunta" => Self::Ask,
            "done" | "terminei" | "fim" => Self::Done,
            _ => Self::Note,
        }
    }
}

/// Uma mensagem do canal. `id` e sequencial (1-based) e nunca se repete.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct BusMessage {
    pub id: u32,
    pub sender: String,
    pub recipients: Vec<String>,
    #[serde(default)]
    pub kind: MessageKind,
    pub content: String,
    #[serde(default)]
    pub created_ms: u64,
}

impl BusMessage {
    /// `#1 dev -> revisor [handoff]: implementei X`
    pub fn line(&self) -> String {
        format!(
            "#{} {} -> {} [{}]: {}",
            self.id,
            self.sender,
            self.recipients.join(", "),
            self.kind.as_str(),
            self.content
        )
    }
}

fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Canal com historico e cursor de leitura por participante.
#[derive(Debug, Clone, Default, serde::Serialize, serde::Deserialize)]
pub struct Channel {
    #[serde(default)]
    participants: Vec<String>,
    #[serde(default)]
    cursors: BTreeMap<String, u32>,
    #[serde(default)]
    messages: Vec<BusMessage>,
}

impl Channel {
    pub fn new<I, S>(participants: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
    {
        let mut channel = Self::default();
        for name in participants {
            // `new` ignora nome vazio/repetido: quem valida e `register`.
            let _ = channel.register(name.as_ref(), 0);
        }
        channel
    }

    /// Registra um participante. `start_after` e o cursor inicial: use `last_id()`
    /// para um recem-chegado nao ser inundado com o historico antigo.
    pub fn register(&mut self, name: &str, start_after: u32) -> Result<(), ChannelError> {
        let name = name.trim();
        if name.is_empty() {
            return Err(ChannelError("nome de participante vazio".into()));
        }
        if self.participants.iter().any(|p| p == name) {
            return Err(ChannelError(format!("participante ja registrado: {name}")));
        }
        self.participants.push(name.to_string());
        self.cursors.insert(name.to_string(), start_after);
        Ok(())
    }

    pub fn participants(&self) -> &[String] {
        &self.participants
    }

    pub fn contains(&self, name: &str) -> bool {
        self.participants.iter().any(|p| p == name)
    }

    /// Id da ultima mensagem do canal (0 se vazio).
    pub fn last_id(&self) -> u32 {
        self.messages.last().map(|m| m.id).unwrap_or(0)
    }

    /// Traduz `to` (lista vazia ou `["*"]`) para a lista final de destinatarios.
    pub fn resolve_recipients(
        &self,
        sender: &str,
        to: &[String],
    ) -> Result<Vec<String>, ChannelError> {
        if !self.contains(sender) {
            return Err(ChannelError(format!("remetente nao registrado: {sender}")));
        }
        let items: Vec<String> = to
            .iter()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();

        // Sem destinatario = todos (o mesmo que `["*"]`).
        if items.is_empty() || items.iter().any(|s| s == ALL) {
            let targets: Vec<String> = self
                .participants
                .iter()
                .filter(|p| p.as_str() != sender)
                .cloned()
                .collect();
            if targets.is_empty() {
                return Err(ChannelError("nao ha outros participantes no canal".into()));
            }
            return Ok(targets);
        }

        let mut resolved: Vec<String> = Vec::new();
        for name in items {
            if !self.contains(&name) {
                return Err(ChannelError(format!("participante desconhecido: {name}")));
            }
            if !resolved.contains(&name) {
                resolved.push(name);
            }
        }
        Ok(resolved)
    }

    /// Envia uma mensagem. O id sai do proprio canal (sequencial).
    pub fn send(
        &mut self,
        sender: &str,
        to: &[String],
        kind: MessageKind,
        content: &str,
    ) -> Result<BusMessage, ChannelError> {
        let content = content.trim();
        if content.is_empty() {
            return Err(ChannelError("mensagem vazia".into()));
        }
        let recipients = self.resolve_recipients(sender, to)?;
        let message = BusMessage {
            id: self.last_id() + 1,
            sender: sender.to_string(),
            recipients,
            kind,
            content: content.to_string(),
            created_ms: now_ms(),
        };
        self.messages.push(message.clone());
        Ok(message)
    }

    /// Mensagens ainda nao lidas por `name` (nao avanca o cursor).
    pub fn inbox(&self, name: &str) -> Result<Vec<BusMessage>, ChannelError> {
        let cursor = self.cursor(name)?;
        Ok(self
            .messages
            .iter()
            .filter(|m| m.id > cursor && m.recipients.iter().any(|r| r == name))
            .cloned()
            .collect())
    }

    /// Cursor de leitura atual (ultima mensagem ja entregue).
    pub fn cursor(&self, name: &str) -> Result<u32, ChannelError> {
        self.cursors
            .get(name)
            .copied()
            .ok_or_else(|| ChannelError(format!("participante desconhecido: {name}")))
    }

    /// Entrega as mensagens nao lidas e avanca o cursor de `name`.
    pub fn drain(&mut self, name: &str) -> Result<Vec<BusMessage>, ChannelError> {
        let pending = self.inbox(name)?;
        if let Some(last) = pending.last() {
            self.cursors.insert(name.to_string(), last.id);
        }
        Ok(pending)
    }

    /// Existe mensagem nao lida para algum participante?
    pub fn has_pending(&self) -> bool {
        self.participants.iter().any(|name| self.pending_for(name))
    }

    pub fn pending_for(&self, name: &str) -> bool {
        self.cursor(name)
            .map(|cursor| {
                self.messages
                    .iter()
                    .any(|m| m.id > cursor && m.recipients.iter().any(|r| r == name))
            })
            .unwrap_or(false)
    }

    pub fn history(&self) -> &[BusMessage] {
        &self.messages
    }

    pub fn transcript(&self) -> String {
        if self.messages.is_empty() {
            return "(canal vazio)".to_string();
        }
        self.messages
            .iter()
            .map(|m| m.line())
            .collect::<Vec<_>>()
            .join("\n")
    }
}

/// Canal compartilhado entre agentes e ferramentas: `Mutex` por dentro.
///
/// E o que `ToolContext` carrega: o handler de `send_message`/`read_messages` roda
/// no meio do turno de um participante e precisa do mesmo estado que a orquestracao.
#[derive(Debug)]
pub struct Bus {
    inner: Mutex<Channel>,
}

impl Bus {
    pub fn new<I, S>(participants: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
    {
        Self {
            inner: Mutex::new(Channel::new(participants)),
        }
    }

    pub fn from_channel(channel: Channel) -> Self {
        Self {
            inner: Mutex::new(channel),
        }
    }

    /// Lock tolerante a veneno: se um participante entrou em panico segurando o
    /// canal, o estado continua utilizavel (o canal nao e fonte de verdade do disco).
    fn lock(&self) -> std::sync::MutexGuard<'_, Channel> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn register(&self, name: &str, start_after: u32) -> Result<(), ChannelError> {
        self.lock().register(name, start_after)
    }

    pub fn send(
        &self,
        sender: &str,
        to: &[String],
        kind: MessageKind,
        content: &str,
    ) -> Result<BusMessage, ChannelError> {
        self.lock().send(sender, to, kind, content)
    }

    pub fn drain(&self, name: &str) -> Result<Vec<BusMessage>, ChannelError> {
        self.lock().drain(name)
    }

    pub fn inbox(&self, name: &str) -> Result<Vec<BusMessage>, ChannelError> {
        self.lock().inbox(name)
    }

    pub fn has_pending(&self) -> bool {
        self.lock().has_pending()
    }

    pub fn pending_for(&self, name: &str) -> bool {
        self.lock().pending_for(name)
    }

    pub fn history(&self) -> Vec<BusMessage> {
        self.lock().history().to_vec()
    }

    pub fn transcript(&self) -> String {
        self.lock().transcript()
    }

    pub fn participants(&self) -> Vec<String> {
        self.lock().participants().to_vec()
    }

    pub fn last_id(&self) -> u32 {
        self.lock().last_id()
    }

    /// Copia do estado (para inspecao/serializacao em teste).
    pub fn snapshot(&self) -> Channel {
        self.lock().clone()
    }
}

/// Quem e o agente que esta rodando + o canal que ele pode usar.
///
/// E o campo que `ToolContext` carrega (`ADR-027`): sem ele as ferramentas de canal
/// respondem "canal indisponivel" em vez de quebrar o despacho.
#[derive(Debug, Clone)]
pub struct Member {
    pub name: String,
    pub bus: Arc<Bus>,
}

impl Member {
    pub fn new(name: impl Into<String>, bus: Arc<Bus>) -> Self {
        Self {
            name: name.into(),
            bus,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn canal() -> Channel {
        Channel::new(["dev", "revisor", "qa"])
    }

    #[test]
    fn asterisco_resolve_para_todos_menos_o_remetente() {
        let mut c = canal();
        let m = c
            .send("dev", &[ALL.to_string()], MessageKind::Note, "oi")
            .unwrap();
        assert_eq!(m.recipients, vec!["revisor".to_string(), "qa".to_string()]);
        assert_eq!(m.id, 1);
    }

    #[test]
    fn sem_destinatario_e_todos() {
        let mut c = canal();
        let m = c.send("dev", &[], MessageKind::Note, "oi").unwrap();
        assert_eq!(m.recipients.len(), 2);
    }

    #[test]
    fn destinatario_desconhecido_e_erro_previsto() {
        let mut c = canal();
        let err = c
            .send("dev", &["ninguem".into()], MessageKind::Note, "x")
            .unwrap_err();
        assert!(err.to_string().contains("desconhecido"), "{err}");
    }

    #[test]
    fn remetente_nao_registrado_e_mensagem_vazia_sao_recusados() {
        let mut c = canal();
        assert!(c
            .send("intruso", &[ALL.into()], MessageKind::Note, "x")
            .is_err());
        assert!(c
            .send("dev", &[ALL.into()], MessageKind::Note, "   ")
            .is_err());
        assert!(
            c.history().is_empty(),
            "nada entra no canal quando o envio falha"
        );
    }

    #[test]
    fn cursor_por_participante_ler_nao_rouba_do_colega() {
        let mut c = canal();
        c.send("dev", &[ALL.into()], MessageKind::Note, "para os dois")
            .unwrap();
        let do_revisor = c.drain("revisor").unwrap();
        assert_eq!(do_revisor.len(), 1);
        // O qa ainda tem a mesma mensagem pendente.
        assert!(c.pending_for("qa"));
        let do_qa = c.drain("qa").unwrap();
        assert_eq!(do_qa.len(), 1);
        // Quem ja leu nao recebe de novo.
        assert!(c.drain("revisor").unwrap().is_empty());
        assert!(!c.has_pending());
    }

    #[test]
    fn remetente_nao_recebe_a_propria_mensagem_coletiva() {
        let mut c = canal();
        c.send("dev", &[ALL.into()], MessageKind::Note, "oi")
            .unwrap();
        assert!(!c.pending_for("dev"));
    }

    #[test]
    fn recem_chegado_com_start_after_nao_e_inundado() {
        let mut c = canal();
        c.send("dev", &[ALL.into()], MessageKind::Note, "historico")
            .unwrap();
        c.register("novo", c.last_id()).unwrap();
        assert!(c.drain("novo").unwrap().is_empty());
        c.send(
            "dev",
            &["novo".into()],
            MessageKind::Handoff,
            "agora e com voce",
        )
        .unwrap();
        let recebidas = c.drain("novo").unwrap();
        assert_eq!(recebidas.len(), 1);
        assert_eq!(recebidas[0].kind, MessageKind::Handoff);
    }

    #[test]
    fn registro_repetido_e_nome_vazio_sao_recusados() {
        let mut c = canal();
        assert!(c.register("dev", 0).is_err());
        assert!(c.register("  ", 0).is_err());
    }

    #[test]
    fn tipo_desconhecido_cai_em_note() {
        assert_eq!(MessageKind::parse("handoff"), MessageKind::Handoff);
        assert_eq!(MessageKind::parse("HANDOFF"), MessageKind::Handoff);
        assert_eq!(MessageKind::parse("sei la"), MessageKind::Note);
        assert_eq!(MessageKind::Note.as_str(), "note");
    }

    #[test]
    fn transcript_mostra_remetente_destinatarios_e_tipo() {
        let mut c = canal();
        c.send(
            "dev",
            &["revisor".into()],
            MessageKind::Handoff,
            "implementei X",
        )
        .unwrap();
        let t = c.transcript();
        assert!(
            t.contains("#1 dev -> revisor [handoff]: implementei X"),
            "{t}"
        );
    }

    #[test]
    fn canal_serializa_e_volta_com_cursores() {
        let mut c = canal();
        c.send("dev", &[ALL.into()], MessageKind::Ask, "pergunta")
            .unwrap();
        c.drain("revisor").unwrap();
        let json = serde_json::to_string(&c).unwrap();
        let voltou: Channel = serde_json::from_str(&json).unwrap();
        assert!(
            voltou.pending_for("qa"),
            "cursor do qa devia estar preservado"
        );
        assert!(!voltou.pending_for("revisor"));
        assert_eq!(voltou.last_id(), 1);
    }

    #[test]
    fn bus_compartilhado_envia_e_le_entre_threads() {
        let bus = Arc::new(Bus::new(["dev", "revisor"]));
        let b2 = Arc::clone(&bus);
        let t = std::thread::spawn(move || {
            b2.send(
                "dev",
                &["revisor".into()],
                MessageKind::Handoff,
                "de outra thread",
            )
            .unwrap();
        });
        t.join().unwrap();
        let recebidas = bus.drain("revisor").unwrap();
        assert_eq!(recebidas.len(), 1);
        assert_eq!(recebidas[0].content, "de outra thread");
    }
}
