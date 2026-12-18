//! Casca grafica (Tauri) do REX.
//!
//! **Fina de proposito**: toda a logica vive em `rex-service` (com testes proprios).
//! Aqui so existe a ponte: comando -> `TurnService` -> evento para a janela.

use std::sync::Arc;

use rex_core::{LlmClient, RexConfig};
use rex_llm::OpenRouterClient;
use rex_service::{
    diagnose_service, Doctor, IndexStatus, LlmSource, RoleInfo, SessionInfo, TeamReport, Transcript,
    TurnReport, TurnService,
};
use tauri::{Emitter, State};

/// Informacoes que a janela mostra no cabecalho.
#[derive(Debug, Clone, serde::Serialize)]
pub struct AppInfo {
    pub version: String,
    pub workspace: String,
    pub model: String,
    pub web_enabled: bool,
    pub turn_ceiling: Option<u32>,
}

/// Fonte de modelo de producao: um cliente novo por turno (a chave vem do ambiente).
fn real_llm() -> Arc<dyn LlmSource> {
    Arc::new(|| -> Box<dyn LlmClient> { Box::new(OpenRouterClient::from_env()) })
}

/// Monta o servico (separado para permitir teste sem abrir janela).
pub fn build_service(cfg: RexConfig, llm: Arc<dyn LlmSource>) -> Arc<TurnService> {
    Arc::new(TurnService::with_default_shell(cfg, llm))
}

#[tauri::command]
fn info(svc: State<'_, Arc<TurnService>>) -> AppInfo {
    let cfg = svc.cfg();
    AppInfo {
        version: env!("CARGO_PKG_VERSION").to_string(),
        workspace: cfg.workspace.display().to_string(),
        model: cfg.model.clone(),
        web_enabled: cfg.web_enabled,
        turn_ceiling: cfg.effective_turn_ceiling(),
    }
}

#[tauri::command]
fn index_status(svc: State<'_, Arc<TurnService>>) -> IndexStatus {
    svc.index_status()
}

/// Diagnostico de ambiente (ADR-034/ADR-035): o mesmo relatorio do `rex doctor`.
///
/// Somente leitura: nao chama o modelo, nao abre rede, nao executa shell. A chave
/// vem mascarada porque este relatorio costuma ser colado num issue.
#[tauri::command]
fn doctor(svc: State<'_, Arc<TurnService>>) -> Doctor {
    diagnose_service(&svc)
}

/// Historico do workspace para o seletor da janela (ADR-030). Vem vazio quando o
/// historico esta desligado (`REX_SESSIONS=off`): a janela nao mostra o seletor.
#[tauri::command]
fn sessions(svc: State<'_, Arc<TurnService>>) -> Vec<SessionInfo> {
    svc.sessions()
}

/// Sessao que recebe os proximos turnos (`None` = historico desligado/ainda sem turno).
#[tauri::command]
fn session_id(svc: State<'_, Arc<TurnService>>) -> Option<String> {
    svc.session_id()
}

/// Abre uma sessao nova (`id` ausente) ou escolhe uma existente pelo id.
#[tauri::command]
fn new_session(id: Option<String>, svc: State<'_, Arc<TurnService>>) -> Option<String> {
    svc.new_session(id.as_deref())
}

/// Transcricao completa de uma sessao (ADR-024) para a thread continua da janela.
///
/// `id` ausente = sessao corrente. `None` = historico desligado, id invalido ou
/// nenhuma sessao corrente: a janela cai na lista de sessoes em vez de quebrar.
#[tauri::command]
fn session_transcript(
    id: Option<String>,
    svc: State<'_, Arc<TurnService>>,
) -> Option<Transcript> {
    svc.transcript(id.as_deref())
}

/// Papeis disponiveis para o seletor de equipe (nome, papel, instrucao).
#[tauri::command]
fn roster() -> Vec<RoleInfo> {
    TurnService::roster_info()
}

/// Botao "parar": a bandeira e lida no topo da volta seguinte.
#[tauri::command]
fn cancel_turn(svc: State<'_, Arc<TurnService>>) -> bool {
    svc.cancel()
}

/// Resposta da janela a um pedido de aprovacao (ADR-025). `false` = o pedido ja
/// nao existia (prazo vencido ou turno cancelado) — a UI pode ignorar.
#[tauri::command]
fn respond_approval(id: String, allow: bool, svc: State<'_, Arc<TurnService>>) -> bool {
    svc.respond_approval(&id, allow)
}

/// Roda um turno fora da thread da interface e transmite o progresso por evento.
///
/// `async` + `spawn_blocking`: a janela continua respondendo enquanto o turno roda
/// (a chamada ao modelo e o shell sao bloqueantes).
#[tauri::command]
async fn run_turn(
    query: String,
    app: tauri::AppHandle,
    svc: State<'_, Arc<TurnService>>,
) -> Result<TurnReport, String> {
    // Recusa cedo: sem isso um segundo clique ocuparia uma thread de bloqueio so para
    // receber o mesmo erro do servico.
    if svc.is_running() {
        return Err("ja existe um turno em andamento".to_string());
    }
    let svc = Arc::clone(&svc);
    let handle = tauri::async_runtime::spawn_blocking(move || {
        svc.run_turn(&query, move |event| {
            let _ = app.emit("turn-event", event);
        })
    });
    match handle.await {
        Ok(Ok(report)) => Ok(report),
        Ok(Err(e)) => Err(e.to_string()),
        Err(e) => Err(format!("turno abortou: {e}")),
    }
}

/// Roda a equipe (ADR-027) fora da thread da interface, com o mesmo stream de
/// eventos do turno simples: cada participante aparece como `team_agent`.
///
/// `max_rounds = 0` (ou ausente) usa o teto de seguranca da equipe.
#[tauri::command]
async fn run_team(
    task: String,
    max_rounds: Option<usize>,
    roster: Option<Vec<String>>,
    app: tauri::AppHandle,
    svc: State<'_, Arc<TurnService>>,
) -> Result<TeamReport, String> {
    if svc.is_running() {
        return Err("ja existe um turno em andamento".to_string());
    }
    // Escolha do seletor da janela (ADR-030): `None`/vazio = equipe padrao,
    // desconhecido = erro com o nome errado (nao cai calado no padrao).
    let specs = TurnService::roster_specs(roster.as_deref()).map_err(|e| e.to_string())?;
    let svc = Arc::clone(&svc);
    let rounds = max_rounds.filter(|n| *n > 0);
    let handle = tauri::async_runtime::spawn_blocking(move || {
        svc.run_team(&task, specs, rounds, move |event| {
            let _ = app.emit("turn-event", event);
        })
    });
    match handle.await {
        Ok(Ok(report)) => Ok(report),
        Ok(Err(e)) => Err(e.to_string()),
        Err(e) => Err(format!("equipe abortou: {e}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rex_llm::ScriptedLlm;
    use rex_service::TurnService;
    use rex_tools::FakeShell;

    /// A ponte que a janela usa: `build_service` + `run_turn` com stream de evento.
    #[test]
    fn a_casca_roda_um_turno_e_emite_eventos() {
        let llm: Arc<dyn LlmSource> = Arc::new(|| -> Box<dyn LlmClient> {
            Box::new(ScriptedLlm::new(vec![ScriptedLlm::answer("ok da janela")]))
        });
        let svc = TurnService::new(RexConfig::default(), llm, Arc::new(FakeShell::ok("ok")));
        let vistos = Arc::new(std::sync::Mutex::new(0usize));
        let bag = Arc::clone(&vistos);
        let report = svc
            .run_turn("oi", move |_| *bag.lock().unwrap() += 1)
            .expect("turno");
        assert_eq!(report.answer, "ok da janela");
        assert!(*vistos.lock().unwrap() >= 2, "esperava eventos de progresso");
    }

    /// `build_service` usa o shell de verdade, mas nao executa nada sem tool call.
    #[test]
    fn build_service_monta_com_a_config_recebida() {
        let llm: Arc<dyn LlmSource> = Arc::new(|| -> Box<dyn LlmClient> {
            Box::new(ScriptedLlm::new(vec![ScriptedLlm::answer("x")]))
        });
        let mut cfg = RexConfig::default();
        cfg.model = "teste/modelo".to_string();
        let svc = build_service(cfg, llm);
        assert_eq!(svc.cfg().model, "teste/modelo");
        assert!(!svc.is_running());
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let cfg = RexConfig::default().with_env();
    let svc = build_service(cfg, real_llm());

    tauri::Builder::default()
        .manage(svc)
        .invoke_handler(tauri::generate_handler![
            info,
            index_status,
            doctor,
            sessions,
            session_id,
            session_transcript,
            new_session,
            roster,
            cancel_turn,
            respond_approval,
            run_turn,
            run_team
        ])
        .run(tauri::generate_context!())
        .expect("falha ao iniciar a janela do REX");
}
