//! Servico de turnos: um turno por vez, com stream de eventos e cancelamento.

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;

use rex_agent::{Agent, Metrics, TurnEvent};
use rex_budget::meter::StopReason;
use rex_core::{LlmClient, RexConfig, RexError, RexResult, ShellRunner};
use rex_index::{IndexHandle, IndexWatcher};
use rex_tools::registry::ToolContext;

use crate::approval::ApprovalDesk;

/// Quem fabrica o cliente do modelo para cada turno (a casca injeta o provedor).
pub trait LlmSource: Send + Sync {
    fn create(&self) -> Box<dyn LlmClient>;
}

impl<F> LlmSource for F
where
    F: Fn() -> Box<dyn LlmClient> + Send + Sync,
{
    fn create(&self) -> Box<dyn LlmClient> {
        self()
    }
}

/// Raiz, arquivos e simbolos do workspace indexado.
#[derive(Debug, Clone, Default, serde::Serialize)]
pub struct IndexStatus {
    pub root: String,
    pub files: usize,
    pub source_files: usize,
    pub symbols: usize,
    /// Arquivos-fonte cujos simbolos vieram de um AST real (ADR-022).
    pub ast_files: usize,
    /// Arquivos-fonte que vieram do cache nesta atualizacao (nao foram relidos).
    pub reused: usize,
    /// Arquivos-fonte re-parseados nesta atualizacao.
    pub parsed: usize,
    /// Referencias extraidas do codigo (arestas do grafo, ADR-020).
    ///
    /// Fica ao lado de `symbols` de proposito: e o par que diz se o indice so
    /// catalogou nomes ou se tambem sabe quem usa quem.
    pub refs: usize,
}

/// Resultado de um turno, com o que a interface precisa mostrar.
#[derive(Debug, Clone, serde::Serialize)]
pub struct TurnReport {
    pub answer: String,
    pub stop: StopReason,
    pub metrics: Metrics,
    /// Quantos eventos foram emitidos no stream (prova de que a UI recebeu progresso).
    pub events: usize,
    /// Sessao onde este turno foi gravado (`None` = historico desligado, ADR-024).
    pub session: Option<String>,
}

/// Toda a API da casca grafica. Clonavel: cada clone compartilha o mesmo estado.
#[derive(Clone)]
pub struct TurnService {
    pub(crate) cfg: RexConfig,
    pub(crate) llm: Arc<dyn LlmSource>,
    pub(crate) shell: Arc<dyn ShellRunner + Send + Sync>,
    pub(crate) cancel: Arc<AtomicBool>,
    pub(crate) running: Arc<AtomicBool>,
    /// Indice vivo do workspace (ADR-018): um so por servico, compartilhado pelos turnos.
    pub(crate) index: Arc<IndexHandle>,
    /// Sessao corrente da janela (ADR-024): `None` ate o primeiro turno.
    pub(crate) session: Arc<Mutex<Option<String>>>,
    /// Mesa de aprovacao (ADR-025): o turno bloqueia ate a janela responder.
    pub(crate) approval: Arc<ApprovalDesk>,
    /// Cache de ferramenta entre turnos (ADR-046, F8.2): o turno 2 relê do cache o
    /// que o turno 1 leu — zero disco/rede — e a versao `(mtime, size)` de cada
    /// arquivo decide se a entrada ainda vale.
    pub(crate) cache: Arc<Mutex<rex_tools::cache::ToolCache>>,
}

impl TurnService {
    pub fn new(
        cfg: RexConfig,
        llm: Arc<dyn LlmSource>,
        shell: Arc<dyn ShellRunner + Send + Sync>,
    ) -> Self {
        let index = Arc::new(IndexHandle::new(&cfg.workspace));
        Self {
            cfg,
            llm,
            shell,
            cancel: Arc::new(AtomicBool::new(false)),
            running: Arc::new(AtomicBool::new(false)),
            index,
            session: Arc::new(Mutex::new(None)),
            approval: Arc::new(ApprovalDesk::new()),
            cache: Arc::new(Mutex::new(rex_tools::cache::ToolCache::new())),
        }
    }

    /// Sessao corrente (a que recebe os turnos desta janela).
    pub fn session_id(&self) -> Option<String> {
        self.session.lock().ok().and_then(|g| g.clone())
    }

    /// Abre uma sessao nova (ou escolhe uma existente pelo id): os proximos turnos
    /// vao para aquele arquivo e a retomada vem do historico dele.
    ///
    /// Historico desligado (`REX_SESSIONS=off`) devolve `None` e **nao** mexe na
    /// sessao corrente: o seletor da janela some junto (ADR-030).
    pub fn new_session(&self, id: Option<&str>) -> Option<String> {
        if !self.cfg.sessions_enabled {
            return None;
        }
        let id = id
            .map(|s| s.to_string())
            .unwrap_or_else(rex_session::new_id);
        if let Ok(mut g) = self.session.lock() {
            *g = Some(id.clone());
        }
        Some(id)
    }

    /// Historico do workspace para o seletor da janela (mais recente primeiro).
    ///
    /// Historico desligado por config = lista vazia: a janela nao mostra nada em
    /// vez de mostrar um seletor que nao grava (ADR-030).
    pub fn sessions(&self) -> Vec<rex_session::SessionInfo> {
        if !self.cfg.sessions_enabled {
            return Vec::new();
        }
        rex_session::list(&self.cfg.workspace)
    }

    /// Transcricao completa de uma sessao para a thread da janela (ADR-024).
    ///
    /// `id` ausente = sessao corrente da janela. Devolve `None` quando o historico
    /// esta desligado, quando o id nao e aceitavel como nome de arquivo (chega do
    /// front e viraria caminho) ou quando ainda nao existe sessao corrente.
    /// Sessao inexistente no disco devolve transcricao **vazia**, nao erro: a
    /// janela abre em branco em vez de mostrar falha.
    pub fn transcript(&self, id: Option<&str>) -> Option<rex_session::Transcript> {
        if !self.cfg.sessions_enabled {
            return None;
        }
        let id = match id {
            Some(i) => i.to_string(),
            None => self.session_id()?,
        };
        if !rex_session::is_valid_id(&id) {
            return None;
        }
        let path = rex_session::Session::path_of(&self.cfg.workspace, &id);
        Some(rex_session::transcript(&path, &id))
    }

    /// Contexto das ferramentas com o gate de aprovacao ligado (ADR-025).
    /// Usado pelo turno simples e pela equipe: o gate vale para os dois.
    pub(crate) fn tool_context(&self) -> ToolContext {
        ToolContext::new(
            self.cfg.clone(),
            rex_web::default_fetcher(),
            self.shell.clone(),
        )
        .with_gate(Arc::new(rex_tools::gate::Gate::new(
            self.cfg.approval,
            Some(Arc::clone(&self.approval) as Arc<dyn rex_core::Approver>),
        )))
    }

    /// Aponta para onde os pedidos de aprovacao devem ser entregues.
    pub(crate) fn approval_notify(
        &self,
        cb: Arc<dyn Fn(&rex_core::ApprovalRequest) + Send + Sync>,
    ) {
        self.approval.set_notify(cb);
    }

    /// Sessao a usar neste turno: abre a corrente (ou a mais recente do workspace)
    /// quando o historico esta ligado. Falha de disco = `None` (o turno roda sem log).
    pub(crate) fn session_for_turn(&self) -> Option<rex_session::Session> {
        if !self.cfg.sessions_enabled {
            return None;
        }
        let root = &self.cfg.workspace;
        let id = self
            .session
            .lock()
            .ok()
            .and_then(|g| g.clone())
            .or_else(|| rex_session::latest(root))
            .unwrap_or_else(rex_session::new_id);
        if let Ok(mut g) = self.session.lock() {
            *g = Some(id.clone());
        }
        Some(rex_session::Session::open(
            root,
            &id,
            &root.display().to_string(),
            &self.cfg.model,
        ))
    }

    /// Indice vivo do servico (a casca pode ligar o vigia: `index_handle().start_watch(..)`).
    pub fn index_handle(&self) -> Arc<IndexHandle> {
        Arc::clone(&self.index)
    }

    /// Liga o vigia do indice (`notify` nativo, queda para polling): o indice se atualiza
    /// sozinho enquanto a janela esta aberta.
    pub fn watch_index(&self, interval_ms: u64) -> Arc<IndexWatcher> {
        self.index.start_watch(interval_ms)
    }

    /// Casca de producao: shell de verdade (persistente por padrao, ADR-017).
    pub fn with_default_shell(cfg: RexConfig, llm: Arc<dyn LlmSource>) -> Self {
        let shell = rex_tools::default_shell(&cfg);
        Self::new(cfg, llm, shell)
    }

    pub fn cfg(&self) -> &RexConfig {
        &self.cfg
    }

    pub fn running_flag(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.running)
    }

    /// Injeta a flag de cancelamento (a casca pode querer a mesma flag em varios lugares).
    pub fn with_cancel_flag(mut self, flag: Arc<AtomicBool>) -> Self {
        self.cancel = flag;
        self
    }

    /// Flag de cancelamento compartilhada (usada por testes e pela casca grafica).
    pub fn cancel_flag(&self) -> Arc<AtomicBool> {
        Arc::clone(&self.cancel)
    }

    /// Estado do indice para o painel (nunca falha: workspace ilegivel = zeros).
    pub fn index_status(&self) -> IndexStatus {
        let delta = self.index.refresh();
        let stats = self.index.stats();
        IndexStatus {
            root: self.cfg.workspace.display().to_string(),
            files: stats.files,
            source_files: stats.source_files,
            symbols: stats.symbols,
            ast_files: stats.ast_files,
            reused: delta.reused,
            parsed: delta.parsed,
            refs: stats.refs,
        }
    }

    /// Mesa de aprovacao (ADR-025). A casca responde com `respond_approval`.
    pub fn approval(&self) -> Arc<ApprovalDesk> {
        Arc::clone(&self.approval)
    }

    /// Resposta da janela a um pedido de aprovacao. `false` = ja nao existia.
    pub fn respond_approval(&self, id: &str, allow: bool) -> bool {
        self.approval.respond(id, allow)
    }

    pub fn is_running(&self) -> bool {
        self.running.load(Ordering::SeqCst)
    }

    /// Pede parada. Devolve `true` se havia um turno em andamento para parar.
    ///
    /// Tambem nega pedidos de aprovacao pendentes (ADR-025): sem isso o turno ficaria
    /// bloqueado no gate ate o prazo vencer, mesmo com o "parar" acionado.
    pub fn cancel(&self) -> bool {
        let was = self.running.load(Ordering::SeqCst);
        self.cancel.store(true, Ordering::SeqCst);
        self.approval.deny_all();
        was
    }

    /// Roda um turno **bloqueante**, emitindo eventos para `sink`.
    /// Recusa se ja houver turno em andamento (um turno por vez).
    pub fn run_turn<S>(&self, query: &str, sink: S) -> RexResult<TurnReport>
    where
        S: FnMut(&TurnEvent) + Send + 'static,
    {
        if self.running.swap(true, Ordering::SeqCst) {
            return Err(RexError::Tool(
                "ja existe um turno em andamento".to_string(),
            ));
        }
        self.cancel.store(false, Ordering::SeqCst);
        let out = self.run_inner(query, sink);
        self.running.store(false, Ordering::SeqCst);
        out
    }

    fn run_inner<S>(&self, query: &str, sink: S) -> RexResult<TurnReport>
    where
        S: FnMut(&TurnEvent) + Send + 'static,
    {
        let counter = Arc::new(AtomicUsize::new(0));
        let sink = Arc::new(Mutex::new(sink));
        let observer = {
            let counter = Arc::clone(&counter);
            let sink = Arc::clone(&sink);
            Arc::new(move |event: &TurnEvent| {
                counter.fetch_add(1, Ordering::SeqCst);
                if let Ok(mut f) = sink.lock() {
                    f(event);
                }
            })
        };

        // Aviso da mesa de aprovacao (ADR-025): o pedido vira evento no stream do turno,
        // que e o canal por onde a janela descobre o que esta esperando resposta.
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

        let tools = self.tool_context();
        // Cache de ferramenta entre turnos (ADR-046, F8.2): sai daqui, roda o turno,
        // volta para o servico. Sem isto o turno 2 releria do disco o que o 1 leu.
        let cache = self
            .cache
            .lock()
            .map(|mut c| std::mem::take(&mut *c))
            .unwrap_or_default();
        let mut agent = Agent::new(self.cfg.clone(), self.llm.create(), tools)
            .with_index(Arc::clone(&self.index))
            .with_cancel(Arc::clone(&self.cancel))
            .with_observer(observer)
            .with_cache(cache);
        // Historico (ADR-024): uma sessao por janela; `Session::open` renumera do disco.
        let session = self.session_for_turn();
        if let Some(s) = &session {
            agent = agent.with_session(s.clone());
        }
        let outcome = agent.run_turn(query);
        // Devolve o cache (mesmo se o turno falhou: o que foi aprendido vale).
        let cache = agent.take_cache();
        if let Ok(mut c) = self.cache.lock() {
            *c = cache;
        }
        let outcome = outcome?;
        Ok(TurnReport {
            answer: outcome.answer,
            stop: outcome.stop,
            metrics: outcome.metrics,
            events: counter.load(Ordering::SeqCst),
            session: session.map(|s| s.id().to_string()),
        })
    }

    /// Roda o turno numa thread propria. A UI continua respondendo enquanto isso.
    pub fn spawn_turn<S>(
        &self,
        query: impl Into<String>,
        sink: S,
    ) -> JoinHandle<RexResult<TurnReport>>
    where
        S: FnMut(&TurnEvent) + Send + 'static,
    {
        let svc = self.clone();
        let query = query.into();
        std::thread::spawn(move || svc.run_turn(&query, sink))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rex_core::{LlmRequest, LlmResponse, ToolCall, Usage};
    use rex_llm::ScriptedLlm;
    use rex_tools::FakeShell;

    fn source(script: Vec<LlmResponse>) -> Arc<dyn LlmSource> {
        let script = Arc::new(Mutex::new(Some(script)));
        Arc::new(move || -> Box<dyn LlmClient> {
            let s = script.lock().unwrap().take().unwrap_or_default();
            Box::new(ScriptedLlm::new(s))
        })
    }

    fn service(script: Vec<LlmResponse>) -> TurnService {
        TurnService::new(
            RexConfig::default(),
            source(script),
            Arc::new(FakeShell::ok("ok")),
        )
    }

    #[test]
    fn turno_emite_stream_de_eventos_e_volta_metricas() {
        let svc = service(vec![
            ScriptedLlm::tool_turn(
                "lendo",
                vec![ToolCall {
                    id: "c1".into(),
                    name: "read_file".into(),
                    args: serde_json::json!({"path": "Cargo.toml"}),
                }],
            ),
            ScriptedLlm::answer("pronto"),
        ]);
        let seen = Arc::new(Mutex::new(Vec::<String>::new()));
        let bag = Arc::clone(&seen);
        let report = svc
            .run_turn("leia Cargo.toml", move |ev| {
                bag.lock().unwrap().push(format!("{ev:?}"));
            })
            .expect("turno");

        assert_eq!(report.stop, StopReason::Completed);
        assert_eq!(report.answer, "pronto");
        assert_eq!(report.metrics.rounds, 2);
        assert!(report.events >= 4, "eventos={}", report.events);

        let seen = seen.lock().unwrap();
        assert!(seen.iter().any(|e| e.contains("Anticipated")));
        assert!(seen.iter().any(|e| e.contains("RoundStarted")));
        assert!(seen
            .iter()
            .any(|e| e.contains("ToolCalled") && e.contains("read_file")));
        assert!(seen.iter().any(|e| e.contains("ToolDone")));
    }

    #[test]
    fn cancelar_encerra_o_turno_na_proxima_volta() {
        /// Modelo que sempre pede ferramenta e, na 1a chamada, aciona o cancelamento.
        struct CancelaNoMeio {
            flag: Arc<AtomicBool>,
            calls: AtomicUsize,
        }
        impl LlmClient for CancelaNoMeio {
            fn complete(&self, _req: &LlmRequest) -> RexResult<LlmResponse> {
                let n = self.calls.fetch_add(1, Ordering::SeqCst);
                if n == 0 {
                    self.flag.store(true, Ordering::SeqCst);
                }
                Ok(LlmResponse {
                    content: "loop".into(),
                    tool_calls: vec![ToolCall {
                        id: format!("c{n}"),
                        name: "list_files".into(),
                        args: serde_json::json!({"path": "."}),
                    }],
                    usage: Usage {
                        prompt_tokens: 1,
                        completion_tokens: 1,
                        cached_tokens: 0,
                    },
                })
            }
        }

        // A flag e a MESMA do servico: o modelo aciona exatamente o que o turno le.
        let flag = Arc::new(AtomicBool::new(false));
        let llm_flag = Arc::clone(&flag);
        let llm: Arc<dyn LlmSource> = Arc::new(move || -> Box<dyn LlmClient> {
            Box::new(CancelaNoMeio {
                flag: Arc::clone(&llm_flag),
                calls: AtomicUsize::new(0),
            })
        });
        let svc = TurnService::new(RexConfig::default(), llm, Arc::new(FakeShell::ok("ok")))
            .with_cancel_flag(flag);

        let report = svc.run_turn("faca algo", |_| {}).expect("turno");
        assert_eq!(report.stop, StopReason::Cancelled);
        // O cancelamento e checado no topo da volta: 1 volta executada, a 2a ja para.
        assert_eq!(
            report.metrics.rounds, 1,
            "parou na volta seguinte ao pedido"
        );
    }

    #[test]
    fn recusa_segundo_turno_enquanto_um_esta_rodando() {
        let svc = service(vec![ScriptedLlm::answer("ok")]);
        svc.running.store(true, Ordering::SeqCst);
        let err = svc.run_turn("x", |_| {}).unwrap_err().to_string();
        assert!(err.contains("turno em andamento"), "{err}");
        svc.running.store(false, Ordering::SeqCst);
    }

    #[test]
    fn index_status_le_o_workspace() {
        let dir = std::env::temp_dir().join(format!("rex_svc_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("a.rs"), "pub fn hello() {}\n").unwrap();
        let svc = TurnService::new(
            RexConfig::new(&dir),
            source(vec![]),
            Arc::new(FakeShell::ok("ok")),
        );
        let st = svc.index_status();
        assert!(st.files >= 1, "{st:?}");
        assert_eq!(st.symbols, 1);
        assert!(st.source_files >= 1);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn spawn_turn_devolve_o_relatorio_em_outra_thread() {
        let svc = service(vec![ScriptedLlm::answer("de thread")]);
        let handle = svc.spawn_turn("oi", |_| {});
        let report = handle.join().expect("join").expect("turno");
        assert_eq!(report.answer, "de thread");
        assert!(!svc.is_running());
    }
}
