//! Equipe na casca (ADR-027 / F7.13): o `TurnService` orquestra os papeis e a
//! janela recebe o progresso pelo mesmo stream de eventos do turno simples.
//!
//! Aqui vive so a adaptacao: `LlmSource` vira `LlmFactory`, o `ToolContext` leva o
//! gate de aprovacao (ADR-025), o indice vivo e o cancelamento — a orquestracao em
//! si continua em `rex-team`, testada la.

use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};

use rex_agent::TurnEvent;
use rex_core::{LlmClient, RexError, RexResult};
use rex_team::{LlmFactory, Team, TeamSpec};

use crate::service::TurnService;

/// Resposta final de um participante, como a janela mostra.
#[derive(Debug, Clone, serde::Serialize)]
pub struct AgentAnswer {
    pub agent: String,
    pub answer: String,
    pub stop: String,
}

/// O que a equipe produziu, no formato que a janela consome.
#[derive(Debug, Clone, serde::Serialize)]
pub struct TeamReport {
    pub task: String,
    pub rounds: usize,
    /// `completed` · `max_rounds` · `round_ceiling` · `team_stagnated`.
    pub stop: String,
    pub transcript: String,
    pub answers: Vec<AgentAnswer>,
    /// Quem participou (na ordem em que falaram).
    pub roster: Vec<String>,
    pub turns: usize,
    pub model_calls: u32,
    pub tool_calls: u32,
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    /// Sessao base no historico (`<base>-<nome>.jsonl` por participante).
    pub session: Option<String>,
    /// Eventos emitidos no stream (prova de que a janela recebeu progresso).
    pub events: usize,
}

/// `LlmSource` (sem nome) usado como `LlmFactory`: os participantes compartilham
/// o mesmo provedor — e o provedor de producao ja escolhe o modelo pela config.
struct SourceFactory {
    source: Arc<dyn crate::service::LlmSource>,
}

impl LlmFactory for SourceFactory {
    fn create(&self, _name: &str) -> Box<dyn LlmClient> {
        self.source.create()
    }
}

impl TurnService {
    /// Roda a equipe **bloqueante**, emitindo o progresso de cada participante.
    ///
    /// Regras iguais as do turno simples: um trabalho por vez no servico, o
    /// cancelamento vale para todos os participantes, e o gate de aprovacao
    /// (ADR-025) continua de pe — comando destrutivo de qualquer um deles espera
    /// a resposta da janela.
    pub fn run_team<S>(
        &self,
        task: &str,
        specs: Vec<TeamSpec>,
        max_rounds: Option<usize>,
        sink: S,
    ) -> RexResult<TeamReport>
    where
        S: FnMut(&TurnEvent) + Send + 'static,
    {
        if self.running.swap(true, Ordering::SeqCst) {
            return Err(RexError::Tool(
                "ja existe um turno em andamento".to_string(),
            ));
        }
        self.cancel.store(false, Ordering::SeqCst);
        let out = self.run_team_inner(task, specs, max_rounds, sink);
        self.running.store(false, Ordering::SeqCst);
        out
    }

    fn run_team_inner<S>(
        &self,
        task: &str,
        specs: Vec<TeamSpec>,
        max_rounds: Option<usize>,
        sink: S,
    ) -> RexResult<TeamReport>
    where
        S: FnMut(&TurnEvent) + Send + 'static,
    {
        let counter = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let sink = Arc::new(Mutex::new(sink));

        // Pedido de aprovacao de qualquer participante cai no mesmo stream.
        {
            let sink = Arc::clone(&sink);
            let counter = Arc::clone(&counter);
            self.approval_notify(Arc::new(move |req: &rex_core::ApprovalRequest| {
                counter.fetch_add(1, Ordering::SeqCst);
                if let Ok(mut f) = sink.lock() {
                    f(&TurnEvent::ApprovalRequested {
                        id: req.id.clone(),
                        what: req.kind.clone(),
                        summary: req.summary.clone(),
                        detail: req.detail.clone(),
                    });
                }
            }));
        }

        let observer: Arc<dyn Fn(&TurnEvent) + Send + Sync> = {
            let sink = Arc::clone(&sink);
            let counter = Arc::clone(&counter);
            Arc::new(move |ev: &TurnEvent| {
                counter.fetch_add(1, Ordering::SeqCst);
                if let Ok(mut f) = sink.lock() {
                    f(ev);
                }
            })
        };

        let tools = self.tool_context();
        let llm: Arc<dyn LlmFactory> = Arc::new(SourceFactory {
            source: Arc::clone(&self.llm),
        });
        let mut team = Team::new(self.cfg.clone(), specs, llm, tools)?
            .with_max_rounds(max_rounds)
            .with_index(Arc::clone(&self.index))
            .with_cancel(Arc::clone(&self.cancel))
            .with_observer(observer);

        // Historico (ADR-024): a equipe grava um `.jsonl` por participante sob a
        // sessao corrente da janela.
        let mut session: Option<String> = None;
        if self.cfg.sessions_enabled {
            let id = self.session_for_turn().map(|s| s.id().to_string());
            if let Some(base) = id {
                team = team.with_session_base(format!("{base}-equipe"));
                session = Some(format!("{base}-equipe"));
            }
        }
        let roster = team.names();
        let res = team.run(task)?;
        Ok(TeamReport {
            task: res.task.clone(),
            rounds: res.rounds,
            stop: res.stopped_reason.clone(),
            transcript: res.transcript(),
            answers: res
                .answers
                .iter()
                .map(|(agent, answer)| AgentAnswer {
                    agent: agent.clone(),
                    answer: answer.clone(),
                    stop: res
                        .stops
                        .iter()
                        .find(|(n, _)| n == agent)
                        .map(|(_, s)| s.as_str().to_string())
                        .unwrap_or_default(),
                })
                .collect(),
            roster,
            turns: res.turns,
            model_calls: res.model_calls,
            tool_calls: res.tool_calls,
            prompt_tokens: res.prompt_tokens,
            completion_tokens: res.completion_tokens,
            session,
            events: counter.load(Ordering::SeqCst),
        })
    }

    /// Equipe na thread propria: a janela continua respondendo enquanto roda.
    pub fn spawn_team<S>(
        &self,
        task: impl Into<String>,
        specs: Vec<TeamSpec>,
        max_rounds: Option<usize>,
        sink: S,
    ) -> std::thread::JoinHandle<RexResult<TeamReport>>
    where
        S: FnMut(&TurnEvent) + Send + 'static,
    {
        let svc = self.clone();
        let task = task.into();
        std::thread::spawn(move || svc.run_team(&task, specs, max_rounds, sink))
    }

    /// Papeis disponiveis para o seletor da janela.
    pub fn default_roster() -> Vec<TeamSpec> {
        rex_team::default_team()
    }

    /// Os papeis no formato que a janela desenha (nome, papel, instrucao).
    pub fn roster_info() -> Vec<RoleInfo> {
        rex_team::default_team()
            .into_iter()
            .map(|s| RoleInfo {
                name: s.name,
                role: s.role,
                instructions: s.instructions,
            })
            .collect()
    }

    /// Traduz a escolha da janela em papeis validos (ADR-030).
    ///
    /// - `None` ou lista vazia = equipe padrao inteira;
    /// - nome desconhecido = `Err` (nao cai calado na equipe padrao: a janela
    ///   precisa saber que errou o pedido);
    /// - duplicata (inclusive em caixa diferente) e ignorada e a ordem da janela
    ///   e preservada — e a ordem que decide quem fala primeiro na rodada 1.
    pub fn roster_specs(names: Option<&[String]>) -> RexResult<Vec<TeamSpec>> {
        let all = rex_team::default_team();
        let Some(names) = names.filter(|n| !n.is_empty()) else {
            return Ok(all);
        };
        let mut out: Vec<TeamSpec> = Vec::new();
        for want in names {
            let want = want.trim();
            if want.is_empty() {
                continue;
            }
            let Some(spec) = all.iter().find(|s| s.name.eq_ignore_ascii_case(want)) else {
                return Err(RexError::Tool(format!("papel desconhecido: {want}")));
            };
            if !out.iter().any(|s| s.name == spec.name) {
                out.push(spec.clone());
            }
        }
        if out.is_empty() {
            return Err(RexError::Tool("nenhum papel escolhido".to_string()));
        }
        Ok(out)
    }
}

/// Um papel como o seletor da janela mostra.
#[derive(Debug, Clone, serde::Serialize)]
pub struct RoleInfo {
    pub name: String,
    pub role: String,
    pub instructions: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roster_specs_sem_escolha_usa_a_equipe_padrao() {
        assert_eq!(TurnService::roster_specs(None).unwrap().len(), 2);
        let vazio: Vec<String> = Vec::new();
        assert_eq!(TurnService::roster_specs(Some(&vazio)).unwrap().len(), 2);
    }

    #[test]
    fn roster_specs_filtra_pela_escolha_da_janela() {
        let nomes = vec!["revisor".to_string()];
        let specs = TurnService::roster_specs(Some(&nomes)).unwrap();
        assert_eq!(specs.len(), 1);
        assert_eq!(specs[0].name, "revisor");
    }

    #[test]
    fn roster_specs_recusa_papel_desconhecido() {
        let nomes = vec!["qa".to_string()];
        let err = TurnService::roster_specs(Some(&nomes))
            .expect_err("papel desconhecido tem de falhar")
            .to_string();
        assert!(err.contains("desconhecido"), "{err}");
        assert!(err.contains("qa"), "{err}");
    }

    #[test]
    fn roster_specs_ignora_duplicata_e_preserva_a_ordem() {
        let nomes = vec![
            "REVISOR".to_string(),
            "dev".to_string(),
            "revisor".to_string(),
        ];
        let specs = TurnService::roster_specs(Some(&nomes)).unwrap();
        let names: Vec<&str> = specs.iter().map(|s| s.name.as_str()).collect();
        assert_eq!(names, vec!["revisor", "dev"]);
    }

    #[test]
    fn roster_info_expoe_nome_e_papel_de_cada_participante() {
        let infos = TurnService::roster_info();
        assert!(infos.len() >= 2, "{infos:?}");
        assert!(infos.iter().any(|r| r.name == "dev" && !r.role.is_empty()));
        assert!(infos.iter().all(|r| !r.instructions.is_empty()));
    }
}
