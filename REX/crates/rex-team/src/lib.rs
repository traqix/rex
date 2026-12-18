//! `rex-team` - varios agentes no mesmo workspace, conversando por um canal (ADR-027).
//!
//! Modelo de execucao: **rodadas**. Na primeira, todos recebem a tarefa; nas
//! seguintes, so entra quem tem mensagem nao lida. A equipe fecha quando ninguem
//! tem nada pendente (ou no teto de rodadas).

pub mod team;

pub use team::{
    default_team, team_system_prompt, LlmFactory, Team, TeamResult, TeamSpec, MAX_AGENT_HISTORY,
    ROUND_CEILING, STOP_COMPLETED, STOP_MAX_ROUNDS, STOP_ROUND_CEILING, STOP_TEAM_STAGNATED,
    TEAM_STAGNATION_LIMIT,
};
