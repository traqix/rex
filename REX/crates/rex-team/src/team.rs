//! Orquestracao da equipe: rodadas, prompts de entrada e fechamento (ADR-027).
//!
//! Espelha `team.py` do harness Python, mas com o canal **tipado** (`MessageKind`:
//! `note`/`handoff`/`ask`/`done`) e as portas injetadas — a equipe nao conhece HTTP
//! nem disco: recebe `LlmFactory`, `ToolContext` base e o `Bus`.

use std::sync::Arc;

use rex_agent::turn::Agent;
use rex_agent::TurnEvent;
use rex_budget::meter::StopReason;
use rex_core::{Bus, BusMessage, Member, RexConfig, RexResult};
use rex_index::handle::IndexHandle;
use rex_tools::registry::ToolContext;

/// A equipe terminou porque ninguem tinha mais nada a dizer.
pub const STOP_COMPLETED: &str = "completed";
/// Bateu o teto de rodadas pedido pelo chamador (`max_rounds`).
pub const STOP_MAX_ROUNDS: &str = "max_rounds";
/// Bateu o teto de seguranca (evita ping-pong infinito).
pub const STOP_ROUND_CEILING: &str = "round_ceiling";
/// Rodadas seguidas sem progresso nenhum (`stagnation_limit`).
pub const STOP_TEAM_STAGNATED: &str = "team_stagnated";

/// Teto de seguranca de rodadas quando `max_rounds` e `None`. 0 = sem teto.
pub const ROUND_CEILING: Option<usize> = Some(24);
/// Rodadas seguidas sem progresso antes de fechar a equipe.
pub const TEAM_STAGNATION_LIMIT: usize = 6;
/// Mensagens (user/assistant) da memoria de cada agente mantidas entre rodadas.
pub const MAX_AGENT_HISTORY: usize = 40;

/// Papel de um agente na equipe.
#[derive(Debug, Clone)]
pub struct TeamSpec {
    pub name: String,
    pub role: String,
    /// Instrucao extra: o que ESTE agente faz.
    pub instructions: String,
}

impl TeamSpec {
    pub fn new(name: &str, role: &str, instructions: &str) -> Self {
        Self {
            name: name.to_string(),
            role: role.to_string(),
            instructions: instructions.to_string(),
        }
    }
}

/// Equipe padrao: quem implementa e quem revisa.
pub fn default_team() -> Vec<TeamSpec> {
    vec![
        TeamSpec::new(
            "dev",
            "desenvolvedor",
            "Implemente as mudancas e rode os testes.",
        ),
        TeamSpec::new(
            "revisor",
            "revisor de codigo",
            "Revise o trabalho do dev e aponte problemas pelo canal.",
        ),
    ]
}

/// Contrato do canal que entra no prompt de sistema de cada participante.
pub fn team_system_prompt(spec: &TeamSpec, roster: &[String]) -> String {
    let others: Vec<&str> = roster
        .iter()
        .filter(|n| n.as_str() != spec.name.as_str())
        .map(|n| n.as_str())
        .collect();
    let others = if others.is_empty() {
        "nenhum".to_string()
    } else {
        others.join(", ")
    };
    let instr = if spec.instructions.trim().is_empty() {
        "Colabore com a equipe."
    } else {
        spec.instructions.trim()
    };
    format!(
        "EQUIPE (canal de mensagens):\n\
         - Voce e '{name}', {role}.\n\
         - Outros participantes: {others}.\n\
         - {instr}\n\
         - Use send_message para falar com um participante (to=['nome']), com\n\
           alguns (to=['a', 'b']) ou com todos (to=['*']).\n\
         - Em send_message, `kind` diz o que a mensagem e: note (recado), handoff\n\
           (passe a tarefa), ask (pergunta) ou done (sua parte terminou).\n\
         - Use read_messages para ler o que chegou para voce.\n\
         - Quando sua parte terminar, responda com um resumo curto do que fez.\n",
        name = spec.name,
        role = spec.role,
        others = others,
        instr = instr
    )
}

/// O que a equipe produziu.
#[derive(Debug, Clone)]
pub struct TeamResult {
    pub task: String,
    pub rounds: usize,
    pub stopped_reason: String,
    /// Historico do canal (todas as mensagens, em ordem).
    pub messages: Vec<BusMessage>,
    /// Desfecho da ultima rodada de cada agente.
    pub answers: Vec<(String, String)>,
    /// Motivo de parada do ultimo turno de cada agente.
    pub stops: Vec<(String, StopReason)>,
    /// Voltas de modelo somadas em toda a equipe.
    pub model_calls: u32,
    /// Chamadas de ferramenta somadas em toda a equipe.
    pub tool_calls: u32,
    /// Tokens de prompt somados.
    pub prompt_tokens: u64,
    /// Tokens de resposta somados.
    pub completion_tokens: u64,
    /// Quantos turnos de agente rodaram (rodadas x participantes ativos).
    pub turns: usize,
    /// Sessao da equipe no historico (ADR-024): cada participante grava em
    /// `<id>-<nome>.jsonl`. `None` = historico desligado.
    pub session: Option<String>,
}

impl TeamResult {
    pub fn completed(&self) -> bool {
        self.stopped_reason == STOP_COMPLETED
    }

    /// Transcricao legivel do canal (uma linha por mensagem).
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

/// Fabrica do cliente do modelo para cada agente (a casca injeta o provedor).
pub trait LlmFactory: Send + Sync {
    fn create(&self, name: &str) -> Box<dyn rex_core::LlmClient>;
}

impl<F> LlmFactory for F
where
    F: Fn(&str) -> Box<dyn rex_core::LlmClient> + Send + Sync,
{
    fn create(&self, name: &str) -> Box<dyn rex_core::LlmClient> {
        self(name)
    }
}

/// A equipe: participantes + canal + tetos.
pub struct Team {
    cfg: RexConfig,
    specs: Vec<TeamSpec>,
    bus: Arc<Bus>,
    base_tools: ToolContext,
    llm: Arc<dyn LlmFactory>,
    max_rounds: Option<usize>,
    round_ceiling: usize,
    stagnation_limit: usize,
    index: Option<Arc<IndexHandle>>,
    cancel: Option<Arc<std::sync::atomic::AtomicBool>>,
    /// Stream de progresso compartilhado pela equipe toda (a casca grafica usa).
    observer: Option<Arc<dyn Fn(&TurnEvent) + Send + Sync>>,
    /// Sessao base no historico: cada participante vira `<base>-<nome>`.
    session_base: Option<String>,
}

impl Team {
    pub fn new(
        cfg: RexConfig,
        specs: Vec<TeamSpec>,
        llm: Arc<dyn LlmFactory>,
        base_tools: ToolContext,
    ) -> RexResult<Self> {
        if specs.is_empty() {
            return Err(rex_core::RexError::Config("equipe sem agentes".to_string()));
        }
        let mut names: Vec<String> = Vec::new();
        for spec in &specs {
            let name = spec.name.trim();
            if name.is_empty() {
                return Err(rex_core::RexError::Config("agente sem nome".to_string()));
            }
            if names.iter().any(|n| n == name) {
                return Err(rex_core::RexError::Config(format!(
                    "nomes duplicados na equipe: {names:?} + {name}"
                )));
            }
            names.push(name.to_string());
        }
        let bus = Arc::new(Bus::new(names.clone()));
        Ok(Self {
            cfg,
            specs,
            bus,
            base_tools,
            llm,
            max_rounds: None,
            round_ceiling: ROUND_CEILING.unwrap_or(0),
            stagnation_limit: TEAM_STAGNATION_LIMIT,
            index: None,
            cancel: None,
            observer: None,
            session_base: None,
        })
    }

    pub fn with_max_rounds(mut self, rounds: Option<usize>) -> Self {
        self.max_rounds = rounds.filter(|n| *n > 0);
        self
    }

    /// Teto de seguranca (0 desliga). So vale quando `max_rounds` e `None`.
    pub fn with_round_ceiling(mut self, ceiling: usize) -> Self {
        self.round_ceiling = ceiling;
        self
    }

    pub fn with_stagnation_limit(mut self, limit: usize) -> Self {
        self.stagnation_limit = limit.max(1);
        self
    }

    pub fn with_index(mut self, index: Arc<IndexHandle>) -> Self {
        self.index = Some(index);
        self
    }

    pub fn with_cancel(mut self, flag: Arc<std::sync::atomic::AtomicBool>) -> Self {
        self.cancel = Some(flag);
        self
    }

    /// Stream de progresso da equipe (ADR-027): cada evento de agente chega
    /// embrulhado em `TeamEvent::TeamAgent` com o nome de quem falou.
    pub fn with_observer(mut self, observer: Arc<dyn Fn(&TurnEvent) + Send + Sync>) -> Self {
        self.observer = Some(observer);
        self
    }

    /// Base do historico da equipe (ADR-024): cada participante grava a propria
    /// sessao `<base>-<nome>`. `None` = nada vai para o disco.
    pub fn with_session_base(mut self, base: impl Into<String>) -> Self {
        self.session_base = Some(base.into());
        self
    }

    /// Emite um evento da equipe (no-op quando nao ha observador).
    fn emit(&self, event: TurnEvent) {
        if let Some(observer) = &self.observer {
            observer(&event);
        }
    }

    /// Canal compartilhado (para inspecao em teste ou para a UI mostrar o transcript).
    pub fn bus(&self) -> Arc<Bus> {
        Arc::clone(&self.bus)
    }

    pub fn names(&self) -> Vec<String> {
        self.specs.iter().map(|s| s.name.clone()).collect()
    }

    /// Prompt do primeiro turno de um participante: a tarefa + o que ja chegou.
    fn task_prompt(&self, spec: &TeamSpec, task: &str, pending: &[BusMessage]) -> String {
        let mut parts = vec![
            format!("TAREFA (do usuario):\n{task}"),
            format!("Voce e '{}' ({}).", spec.name, spec.role),
        ];
        if !pending.is_empty() {
            let lines = pending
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
            parts.push(format!("Mensagens ja recebidas no canal:\n{lines}"));
        }
        parts.push("Comece pelo que e seu. Use o canal para alinhar com os colegas.".to_string());
        parts.join("\n\n")
    }

    /// Prompt das rodadas seguintes: so o que chegou de novo.
    fn inbox_prompt(&self, pending: &[BusMessage]) -> String {
        let lines = pending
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
        format!(
            "Mensagens recebidas no canal:\n{lines}\n\n\
             Continue a tarefa a partir disso e responda com o que precisa ser comunicado."
        )
    }

    /// Monta o agente de um participante com o canal ligado.
    fn agent_for(&self, spec: &TeamSpec) -> Agent {
        let roster = self.names();
        let tools = self
            .base_tools
            .clone()
            .with_member(Member::new(spec.name.clone(), Arc::clone(&self.bus)));
        let mut agent = Agent::new(self.cfg.clone(), self.llm.create(&spec.name), tools)
            .with_extra_prompt(team_system_prompt(spec, &roster));
        if let Some(idx) = &self.index {
            agent = agent.with_index(Arc::clone(idx));
        }
        if let Some(c) = &self.cancel {
            agent = agent.with_cancel(Arc::clone(c));
        }
        // Stream de progresso: o evento do participante vai embrulhado com o nome
        // dele, para a janela saber de quem e a linha sem um caso por papel.
        if let Some(obs) = &self.observer {
            let obs = Arc::clone(obs);
            let nome = spec.name.clone();
            agent = agent.with_observer(Arc::new(move |ev: &TurnEvent| {
                obs(&TurnEvent::TeamAgent {
                    agent: nome.clone(),
                    inner: Box::new(ev.clone()),
                });
            }));
        }
        // Historico (ADR-024): uma sessao por participante, mais os turnos do
        // mesmo agente continuam a numeracao da rodada anterior.
        if let Some(base) = &self.session_base {
            let id = format!("{base}-{}", spec.name);
            agent = agent.with_session(rex_session::Session::open(
                &self.cfg.workspace,
                &id,
                &self.cfg.workspace.display().to_string(),
                &self.cfg.model,
            ));
        }
        agent
    }

    /// Roda a equipe ate ninguem ter mais nada pendente.
    pub fn run(&self, task: &str) -> RexResult<TeamResult> {
        let task = task.trim();
        if task.is_empty() {
            return Err(rex_core::RexError::Config("tarefa vazia".to_string()));
        }
        let mut agents: Vec<(TeamSpec, Agent)> = self
            .specs
            .iter()
            .map(|spec| (spec.clone(), self.agent_for(spec)))
            .collect();

        let mut round_no = 0usize;
        let stopped: &str;
        let mut stagnant = 0usize;
        let mut answers: Vec<(String, String)> = Vec::new();
        let mut stops: Vec<(String, StopReason)> = Vec::new();
        let mut model_calls = 0u32;
        let mut tool_calls = 0u32;
        let mut prompt_tokens = 0u64;
        let mut completion_tokens = 0u64;
        let mut turns = 0usize;

        loop {
            if let Some(max) = self.max_rounds {
                if round_no >= max {
                    stopped = STOP_MAX_ROUNDS;
                    break;
                }
            } else if self.round_ceiling > 0 && round_no >= self.round_ceiling {
                stopped = STOP_ROUND_CEILING;
                break;
            }

            round_no += 1;
            let mut acted = false;
            let mut progress = false;
            // Quem vai falar nesta rodada (so quem tem mensagem nao lida, ou todos na 1a).
            let ativos: Vec<String> = self
                .specs
                .iter()
                .filter(|s| round_no == 1 || self.bus.pending_for(&s.name))
                .map(|s| s.name.clone())
                .collect();
            self.emit(TurnEvent::TeamRound {
                round: round_no,
                active: ativos,
            });
            let antes = self.bus.history().len();

            for (spec, agent) in agents.iter_mut() {
                let pending = self.bus.drain(&spec.name).unwrap_or_default();
                let prompt = if round_no == 1 {
                    self.task_prompt(spec, task, &pending)
                } else if !pending.is_empty() {
                    self.inbox_prompt(&pending)
                } else {
                    continue;
                };
                acted = true;
                let outcome = agent.run_turn(&prompt)?;
                turns += 1;
                model_calls += outcome.metrics.model_calls;
                tool_calls += outcome.metrics.tool_calls;
                prompt_tokens += outcome.metrics.prompt_tokens;
                completion_tokens += outcome.metrics.completion_tokens;
                // Progresso = mexeu no disco ou leu coisa nova (mandar recado nao conta).
                progress = progress || progress_of(&outcome.metrics);
                answers.retain(|(n, _)| n != &spec.name);
                answers.push((spec.name.clone(), outcome.answer.clone()));
                stops.retain(|(n, _)| n != &spec.name);
                stops.push((spec.name.clone(), outcome.stop));
            }

            // Mensagens novas no canal viram evento (a janela mostra o transcript ao vivo).
            for m in self.bus.history().iter().skip(antes) {
                self.emit(TurnEvent::TeamMessage {
                    id: m.id,
                    from: m.sender.clone(),
                    to: m.recipients.clone(),
                    msg_kind: m.kind.as_str().to_string(),
                    chars: m.content.chars().count(),
                });
            }

            if !acted || !self.bus.has_pending() {
                stopped = STOP_COMPLETED;
                break;
            }
            if progress {
                stagnant = 0;
            } else {
                stagnant += 1;
                if stagnant >= self.stagnation_limit {
                    stopped = STOP_TEAM_STAGNATED;
                    break;
                }
            }
        }

        let mut messages = self.bus.history();
        // Ordem de fala: quem falou por ultimo fica no fim (a UI mostra nessa ordem).
        let _ = &mut messages;

        Ok(TeamResult {
            task: task.to_string(),
            rounds: round_no,
            stopped_reason: stopped.to_string(),
            messages,
            answers,
            stops,
            model_calls,
            tool_calls,
            prompt_tokens,
            completion_tokens,
            turns,
            session: self.session_base.clone(),
        })
    }
}

/// Uma rodada foi produtiva? Trocar recado no canal (`send_message`/`read_messages`)
/// **nao** conta: equipe que so conversa estagna e fecha (ADR-027).
fn progress_of(m: &rex_agent::Metrics) -> bool {
    let real = m.tool_calls.saturating_sub(m.channel_calls);
    let blocked_real = m.tool_blocked.min(real);
    real > blocked_real
}

#[cfg(test)]
mod tests {
    use super::*;
    use rex_core::{LlmClient, LlmResponse, RexConfig, ToolCall};
    use rex_llm::ScriptedLlm;

    fn base_tools(dir: &std::path::Path) -> ToolContext {
        ToolContext::new(
            RexConfig::new(dir),
            rex_web::default_fetcher(),
            Arc::new(rex_tools::FakeShell::ok("ok")),
        )
    }

    fn workspace(tag: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-team-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    /// Fabrica roteirizada: cada agente consome a propria fila, em ordem.
    fn factory(scripts: Vec<(&'static str, Vec<LlmResponse>)>) -> Arc<dyn LlmFactory> {
        let scripts: Vec<(String, std::sync::Mutex<Vec<LlmResponse>>)> = scripts
            .into_iter()
            .map(|(n, s)| (n.to_string(), std::sync::Mutex::new(s)))
            .collect();
        Arc::new(move |name: &str| -> Box<dyn LlmClient> {
            let mut script = scripts
                .iter()
                .find(|(n, _)| n == name)
                .map(|(_, s)| s.lock().unwrap().drain(..).collect::<Vec<_>>())
                .unwrap_or_default();
            if script.is_empty() {
                script = vec![ScriptedLlm::answer("nada a fazer")];
            }
            Box::new(ScriptedLlm::new(script))
        })
    }

    #[test]
    fn equipe_vazia_e_nome_duplicado_sao_recusados() {
        let dir = workspace("validacao");
        let llm = factory(vec![]);
        let tools = base_tools(&dir);
        assert!(Team::new(
            RexConfig::new(&dir),
            vec![],
            Arc::clone(&llm),
            tools.clone()
        )
        .is_err());
        let dup = vec![TeamSpec::new("dev", "d", ""), TeamSpec::new("dev", "d", "")];
        let err = match Team::new(RexConfig::new(&dir), dup, llm, tools) {
            Ok(_) => panic!("nomes duplicados deveriam ser recusados"),
            Err(e) => e.to_string(),
        };
        assert!(err.contains("duplicados"), "{err}");
    }

    #[test]
    fn tarefa_vazia_e_recusada_e_prompt_do_canal_lista_os_colegas() {
        let dir = workspace("prompt");
        let llm = factory(vec![]);
        let team = Team::new(RexConfig::new(&dir), default_team(), llm, base_tools(&dir)).unwrap();
        assert!(team.run("   ").is_err());
        let texto = team_system_prompt(&default_team()[0], &team.names());
        assert!(texto.contains("outros".to_lowercase().as_str()) || texto.contains("revisor"));
        assert!(texto.contains("send_message"), "{texto}");
        assert!(texto.contains("handoff"), "{texto}");
        assert!(texto.contains("read_messages"), "{texto}");
    }

    /// Modelo "ping-pong": alterna `send_message` e resposta final, para sempre.
    /// Um turno de agente = uma volta de ferramenta + uma volta de texto.
    struct PingPong {
        calls: std::cell::Cell<usize>,
        peer: String,
        tag: String,
    }

    impl LlmClient for PingPong {
        fn complete(&self, _req: &rex_core::LlmRequest) -> rex_core::RexResult<LlmResponse> {
            let n = self.calls.get();
            self.calls.set(n + 1);
            if n % 2 == 0 {
                Ok(ScriptedLlm::tool_turn(
                    "mandando recado",
                    vec![ToolCall {
                        id: format!("{}-{n}", self.tag),
                        name: "send_message".into(),
                        args: serde_json::json!({
                            "to": [self.peer.clone()],
                            "content": format!("bla {n}")
                        }),
                    }],
                ))
            } else {
                Ok(ScriptedLlm::answer("nada a fazer"))
            }
        }
    }

    /// Equipe que conversa para sempre (o canal nunca esvazia).
    fn ping_pong_factory() -> Arc<dyn LlmFactory> {
        Arc::new(|name: &str| -> Box<dyn LlmClient> {
            let peer = if name == "dev" { "revisor" } else { "dev" };
            Box::new(PingPong {
                calls: std::cell::Cell::new(0),
                peer: peer.to_string(),
                tag: name.to_string(),
            })
        })
    }

    #[test]
    fn teto_de_rodadas_fecha_a_equipe_e_diz_por_que() {
        let dir = workspace("teto");
        // Os dois falam sempre: o canal nunca esvazia, entao sem teto seria infinito.
        let llm = ping_pong_factory();
        let team = Team::new(RexConfig::new(&dir), default_team(), llm, base_tools(&dir))
            .unwrap()
            .with_max_rounds(Some(2))
            .with_round_ceiling(0);
        let res = team.run("converse para sempre").unwrap();
        assert_eq!(res.stopped_reason, STOP_MAX_ROUNDS, "{res:?}");
        assert_eq!(res.rounds, 2);
        assert!(!res.completed());
    }

    #[test]
    fn teto_de_seguranca_vale_quando_nao_ha_max_rounds() {
        let dir = workspace("ceiling");
        let llm = ping_pong_factory();
        let team = Team::new(RexConfig::new(&dir), default_team(), llm, base_tools(&dir))
            .unwrap()
            .with_round_ceiling(3);
        let res = team.run("ping-pong").unwrap();
        assert_eq!(res.stopped_reason, STOP_ROUND_CEILING, "{res:?}");
        assert!(res.rounds <= 3, "rodadas: {}", res.rounds);
    }

    #[test]
    fn estagnacao_fecha_equipe_que_so_troca_recados() {
        let dir = workspace("estagnado");
        let llm = ping_pong_factory();
        let team = Team::new(RexConfig::new(&dir), default_team(), llm, base_tools(&dir))
            .unwrap()
            .with_round_ceiling(0)
            .with_stagnation_limit(2);
        let res = team.run("so conversa").unwrap();
        assert_eq!(res.stopped_reason, STOP_TEAM_STAGNATED, "{res:?}");
    }

    #[test]
    fn metricas_somam_toda_a_equipe() {
        let dir = workspace("metricas");
        let llm = factory(vec![
            ("dev", vec![ScriptedLlm::answer("feito")]),
            ("revisor", vec![ScriptedLlm::answer("ok")]),
        ]);
        let res = Team::new(RexConfig::new(&dir), default_team(), llm, base_tools(&dir))
            .unwrap()
            .run("tarefa")
            .unwrap();
        assert_eq!(res.turns, 2, "os dois agentes rodam na 1a rodada");
        assert_eq!(res.model_calls, 2);
        assert!(res.prompt_tokens > 0 && res.completion_tokens > 0);
        assert_eq!(res.answers.len(), 2);
        assert!(res.completed());
    }

    #[test]
    fn dois_agentes_conversam_e_a_equipe_fecha_no_silencio() {
        let dir = workspace("conversa");
        let llm = factory(vec![
            (
                "dev",
                vec![
                    ScriptedLlm::tool_turn(
                        "implementei",
                        vec![ToolCall {
                            id: "c1".into(),
                            name: "send_message".into(),
                            args: serde_json::json!({"to": ["revisor"], "kind": "handoff", "content": "revise X"}),
                        }],
                    ),
                    ScriptedLlm::answer("minha parte terminou"),
                ],
            ),
            (
                "revisor",
                vec![ScriptedLlm::answer("recebido, nada a revisar")],
            ),
        ]);
        let team = Team::new(RexConfig::new(&dir), default_team(), llm, base_tools(&dir)).unwrap();
        let res = team.run("implemente X").unwrap();
        assert!(res.completed(), "parada: {}", res.stopped_reason);
        assert_eq!(
            res.turns, 2,
            "so o dev age na 2a rodada? nao: 1 rodada cada"
        );
        assert!(res.transcript().contains("handoff"), "{}", res.transcript());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
