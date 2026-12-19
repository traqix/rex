//! O loop do turno: antecipacao -> volta ao modelo -> ferramentas -> compactacao -> tetos.
//!
//! Espelha `agent/turn.py` do harness Python, mas com as portas injetadas: o loop nao
//! conhece HTTP, shell nem disco (§ADRs 006/007).

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use rex_budget::compaction::{
    compact_history_opts, current_round_start, Options as CompactOptions,
    Structure as CompactStructure,
};
use rex_budget::meter::{BudgetMeter, Limits, StopReason};
use rex_core::message::{Grant, Message, Role, ToolCall};
use rex_core::structure::QueryKey;
use rex_core::{LlmClient, LlmRequest, RexConfig, RexResult};
use rex_index::handle::IndexHandle;
use rex_index::index::Index;
use rex_index::memory as mem;
use rex_readstate::coverage::Coverage;
use rex_readstate::policy::GrantRecord;
use rex_tools::cache::{self, ToolCache};
use rex_tools::registry::{ToolContext, ToolOutput};

use crate::anticipate::anticipate;
use crate::events::TurnEvent;
use crate::prompt::system_prompt;

/// Metricas do turno (vão para o log e para o resumo).
#[derive(Debug, Clone, Default, serde::Serialize)]
pub struct Metrics {
    pub rounds: u32,
    pub model_calls: u32,
    pub tool_calls: u32,
    pub tool_blocked: u32,
    /// Chamadas as ferramentas do canal (`send_message`/`read_messages`).
    /// Nao contam como progresso de equipe: trocar recado nao mexe no disco.
    pub channel_calls: u32,
    pub compacted_results: u32,
    /// Linhas-ancora preservadas nos stubs pela compactacao (ADR-021).
    pub compacted_anchors: u32,
    /// Linhas-ancora estruturais: simbolos do indice na faixa lida (ADR-036).
    pub compacted_structural: u32,
    /// Chamadas com argumentos volumosos trocados por marcador (ADR-045).
    pub compacted_args: u32,
    /// Chars de argumento que deixaram de ser reenviados (ADR-045).
    pub compacted_args_chars: u64,
    /// Resultados poupados por pin do arquivo em estudo (F8.4, ADR-047).
    pub pinned_results: u32,
    /// Chars liberados porque o teto context_budget estourou (F8.5, ADR-048).
    pub budget_freed_chars: u64,
    /// Pico de chars do prompt enviado ao modelo no turno (F8.5, ADR-048).
    pub context_chars_peak: usize,
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    /// Tokens de prompt servidos do cache do provedor (ADR-044, F8.1).
    /// `0` = o provedor nao reportou ou o prefixo nao bateu.
    pub prompt_cache_hits: u64,
    pub anticipated_chars: usize,
    pub anticipated_files: usize,
    pub anticipated_web: usize,
    /// Passos de acao antecipados (write/edit + comando de teste).
    pub anticipated_actions: usize,
    /// Alvo resolvido pelo plano de acao.
    pub action_target: Option<String>,
    /// Chamadas resolvidas pelo cache do turno (nao re-executaram).
    pub tool_cache_hits: u32,
    /// Arquivos afetados pelo grafo de referencias (ADR-020).
    pub anticipated_refs: usize,
    /// Arquivos materializados inteiros no prompt por estarem em estudo (F8.6, ADR-049).
    pub studied_files: usize,
    /// Chars desses blocos: aquisicao DURANTE o turno, nao so na antecipacao.
    pub studied_chars: usize,
    /// Chars do bloco de memoria do projeto (F8.8, ADR-051).
    pub memory_chars: usize,
    /// Arquivos-fonte re-parseados na atualizacao do indice vivo (ADR-018).
    pub index_parsed: usize,
    /// Arquivos-fonte reaproveitados do cache do indice (nao voltaram ao disco).
    pub index_reused: usize,
    /// Caracteres do bloco de retomada da sessao que entraram no prompt (ADR-024).
    pub resumed_chars: usize,
    /// Releituras de faixa ja compactada resolvidas pelo indice (ADR-037).
    pub reread_resolved: u32,
    /// Linhas a mais entregues na ampliacao (faixa -> simbolo inteiro).
    pub reread_extra_lines: u32,
}

/// Como o turno terminou.
#[derive(Debug, Clone)]
pub struct TurnOutcome {
    pub answer: String,
    pub stop: StopReason,
    pub metrics: Metrics,
}

/// O agente: config + portas. Um agente pode rodar varios turnos.
pub struct Agent {
    pub cfg: RexConfig,
    pub llm: Box<dyn LlmClient>,
    pub tools: ToolContext,
    /// Indice vivo do workspace (ADR-018): entre turnos so o que mudou e re-parseado.
    /// `None` = varredura completa a cada turno.
    pub index: Option<Arc<IndexHandle>>,
    /// Cancelamento externo (casca grafica); checado no topo de cada volta.
    pub cancel: Option<Arc<AtomicBool>>,
    /// Observador de progresso. `None` = custo zero.
    pub observer: Option<Arc<dyn Fn(&TurnEvent) + Send + Sync>>,
    /// Historico persistente da sessao (ADR-024). `None` = nada vai para o disco.
    pub session: Option<rex_session::Session>,
    /// Conversa entre turnos do MESMO agente (multi-agente, ADR-027): pares
    /// user/assistant em texto. `run_turn` acrescenta o turno e corta em `HISTORY_LIMIT`.
    pub history: Vec<Message>,
    /// Texto extra no prompt de sistema (contrato do canal da equipe, ADR-027).
    pub extra_prompt: String,
    /// Cache de ferramenta que **atravessa turnos** (F8.2, ADR-046): o turno 2 relê
    /// o mesmo `Cargo.toml` do turno 1 sem voltar ao disco.
    pub cache: ToolCache,
    /// Arquivos tocados neste turno (F8.8, ADR-051). Alimenta a nota de sessao que
    /// o turno seguinte le como memoria. Zerado no inicio de cada turno.
    pub touched: Vec<String>,
}

/// Quantas mensagens (user/assistant) da memoria do agente sobrevivem entre turnos.
pub const HISTORY_LIMIT: usize = 40;

impl Agent {
    pub fn new(cfg: RexConfig, llm: Box<dyn LlmClient>, tools: ToolContext) -> Self {
        Self {
            cfg,
            llm,
            tools,
            index: None,
            cancel: None,
            observer: None,
            session: None,
            history: Vec::new(),
            extra_prompt: String::new(),
            cache: ToolCache::new(),
            touched: Vec::new(),
        }
    }

    /// Acrescenta um bloco fixo ao prompt de sistema (ex.: contrato do canal da equipe).
    pub fn with_extra_prompt(mut self, text: impl Into<String>) -> Self {
        self.extra_prompt = text.into();
        self
    }

    /// Entrega ao agente um cache de ferramenta ja' existente (ADR-046, F8.2).
    ///
    /// Quem guarda o cache entre turnos e' o `TurnService`: o `Agent` nasce a cada
    /// turno, e sem isto o turno 2 releria do disco o que o turno 1 ja tinha lido.
    pub fn with_cache(mut self, cache: ToolCache) -> Self {
        self.cache = cache;
        self
    }

    /// Devolve o cache de ferramenta (para o `TurnService` guardar entre turnos).
    pub fn take_cache(&mut self) -> ToolCache {
        std::mem::take(&mut self.cache)
    }

    /// Semeia a memoria do agente com a conversa de turnos anteriores (ADR-027).
    pub fn with_history(mut self, history: Vec<Message>) -> Self {
        self.history = history;
        self
    }

    /// Liga o indice vivo: a antecipacao le o indice ja indexado e so re-parseia o
    /// que mudou desde o turno anterior (ADR-018).
    pub fn with_index(mut self, index: Arc<IndexHandle>) -> Self {
        self.index = Some(index);
        self
    }

    /// Liga o cancelamento externo (botao "parar" da casca).
    pub fn with_cancel(mut self, flag: Arc<AtomicBool>) -> Self {
        self.cancel = Some(flag);
        self
    }

    /// Liga o stream de progresso do turno.
    pub fn with_observer(mut self, observer: Arc<dyn Fn(&TurnEvent) + Send + Sync>) -> Self {
        self.observer = Some(observer);
        self
    }

    /// Liga o historico da sessao (ADR-024): pedido, ferramentas e parada vao para o `.jsonl`.
    pub fn with_session(mut self, session: rex_session::Session) -> Self {
        self.session = Some(session);
        self
    }

    /// Esquema das ferramentas desta volta. Em equipe (ADR-027) o agente tambem
    /// recebe `send_message`/`read_messages`; sozinho, o contrato e o de sempre.
    fn tool_specs(&self) -> Vec<rex_core::ToolSchema> {
        if self.tools.member.is_some() {
            rex_tools::specs::tool_specs_for(true)
        } else {
            rex_tools::specs::tool_specs()
        }
    }

    fn emit(&self, event: TurnEvent) {
        if let Some(observer) = &self.observer {
            observer(&event);
        }
    }

    fn cancelled(&self) -> bool {
        self.cancel
            .as_ref()
            .is_some_and(|f| f.load(Ordering::SeqCst))
    }

    /// Roda um turno completo para `query`. Erros de teto voltam como `TurnOutcome`
    /// (nao como `Err`): o turno termina, o processo nao.
    ///
    /// Envolve `run_loop` para que o fechamento do turno no historico (ADR-024)
    /// aconteca em **toda** saida — conclusao, teto, erro do modelo ou cancelamento.
    /// Falha de escrita no `.jsonl` e ignorada: historico e auditoria, nunca correcao.
    pub fn run_turn(&mut self, query: &str) -> RexResult<TurnOutcome> {
        // F8.8 (ADR-051): a nota de sessao descreve SO' este turno. Sem zerar, um
        // agente reutilizado (equipe, ADR-027) arrastaria os arquivos do turno anterior.
        self.touched.clear();
        if let Some(s) = &mut self.session {
            let _ = s.begin_turn(query);
        }
        let outcome = self.run_loop(query);
        if let (Ok(o), Some(s)) = (&outcome, self.session.as_ref()) {
            let tokens = o.metrics.prompt_tokens + o.metrics.completion_tokens;
            let _ = s.end_turn(&o.answer, o.stop.as_str(), o.metrics.rounds, tokens);
        }
        // Memoria entre turnos (ADR-027): so texto, sem ferramenta. Assim o
        // participante de uma equipe continua de onde parou na rodada seguinte.
        if let Ok(o) = &outcome {
            self.remember(query, &o.answer);
            // Memoria nivel 2 (F8.8, ADR-051): o turno fechado deixa uma nota no
            // `.rex/memory.jsonl` — o que foi pedido e como terminou. Sem isto a
            // nota so' existia nos testes: `append_note` era codigo morto em producao
            // e o turno seguinte recomecava sem saber o que o anterior tentou.
            self.note_turn(query, o);
        }
        outcome
    }

    /// Grava a nota do turno na memoria do projeto (F8.8, ADR-051).
    ///
    /// Nivel 2 da memoria: uma linha JSON no `.rex/memory.jsonl` com o pedido, os
    /// arquivos tocados e o motivo de parada. O turno seguinte — de qualquer sessao —
    /// le isso em `=== NOTAS DE SESSOES ANTERIORES ===` e sabe o que ja foi tentado.
    ///
    /// Falha de disco **nunca** derruba o turno: memoria e' bonus, nao correcao.
    fn note_turn(&self, query: &str, outcome: &TurnOutcome) {
        let at_ms = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        let mut files = self.touched.clone();
        files.dedup();
        files.truncate(8);
        let note = rex_index::memory::Note {
            at_ms,
            session: self
                .session
                .as_ref()
                .map(|s| s.id().to_string())
                .unwrap_or_default(),
            query: rex_index::memory::clip(query, 200),
            files,
            stop: outcome.stop.as_str().to_string(),
        };
        let _ = rex_index::memory::append_note(&self.cfg.workspace, &note);
    }

    /// Guarda o par user/assistant e corta em `HISTORY_LIMIT` mensagens.
    fn remember(&mut self, query: &str, answer: &str) {
        self.history.push(Message::user(query.to_string()));
        self.history
            .push(Message::assistant(answer.to_string(), Vec::new()));
        while self.history.len() > HISTORY_LIMIT {
            // Descarta o par mais antigo (nunca deixa comecar em `assistant`).
            let drop = if self.history.len() >= 2 { 2 } else { 1 };
            self.history.drain(0..drop);
        }
    }

    /// Envelope do laco: o cache de ferramenta vive no `Agent` (F8.2) e e' devolvido
    /// ao lugar mesmo quando o turno falha — um erro de modelo nao pode custar o cache.
    fn run_loop(&mut self, query: &str) -> RexResult<TurnOutcome> {
        let mut cache = std::mem::take(&mut self.cache);
        let out = self.run_loop_with(query, &mut cache);
        self.cache = cache;
        out
    }

    fn run_loop_with(&mut self, query: &str, cache: &mut ToolCache) -> RexResult<TurnOutcome> {
        let mut metrics = Metrics::default();
        let limits = Limits::from_config(&self.cfg);
        let mut meter = BudgetMeter::new();

        // 1) antecipacao deterministica (sem LLM, sem gasto de volta)
        let ant = match &self.index {
            Some(handle) => {
                // Prova por metadados: so o que mudou volta ao disco.
                let delta = handle.refresh();
                metrics.index_parsed = delta.parsed;
                metrics.index_reused = delta.reused;
                handle.read(|idx| anticipate(idx, &self.cfg, query))
            }
            None => anticipate(
                &Index::build(&self.cfg.workspace).unwrap_or_default(),
                &self.cfg,
                query,
            ),
        };
        // Memoria do projeto (F8.8, ADR-051): regenera os fatos derivados do indice
        // (pacotes, entrypoints, modulos centrais, convencoes) quando a geracao mudou.
        // E' o que sobrevive entre turnos/processos e o modelo nunca precisou pedir.
        if self.cfg.memory_chars > 0 {
            if let Some(handle) = &self.index {
                let gen = handle.generation();
                handle.read_graph(|idx, graph| {
                    mem::refresh(&self.cfg.workspace, idx, graph, gen);
                });
            }
        }
        metrics.anticipated_chars = ant.chars;
        metrics.anticipated_files = ant.files.len();
        metrics.anticipated_web = ant.web_urls.len();
        metrics.anticipated_actions = ant.action_steps.len();
        metrics.anticipated_refs = ant.impact_refs;
        metrics.action_target = ant.action_target.clone();

        let mut system = system_prompt(&self.cfg);
        // Memoria do projeto (F8.8, ADR-051): fatos derivados do indice (pacotes,
        // entrypoints, modulos centrais, convencoes) + notas de turnos anteriores.
        // Vem ANTES do resto porque e' o bloco mais estavel do prompt: o prefixo que
        // o provedor consegue cachear (F8.9, ADR-052). Ordem do prefixo, do mais
        // estavel para o mais volatil:
        //   regras fixas -> memoria do projeto -> resumo da sessao -> antecipacao.
        {
            // Escopo (ADR-030): fatos do projeto valem para qualquer sessao; as
            // NOTAS sao da sessao corrente — sessao nova comeca limpa, sem herdar
            // o pedido da anterior. Turno avulso (sem sessao) le' so' notas avulsas.
            let sess_id = self.session.as_ref().map(|s| s.id().to_string());
            let got = mem::render_scoped(
                &self.cfg.workspace,
                self.cfg.memory_chars,
                sess_id.as_deref(),
            );
            if !got.is_empty() {
                metrics.memory_chars = got.chars().count();
                system.push_str("\n\n");
                system.push_str(&got);
            }
        }
        // Retomada da sessao (ADR-024): resumo dos turnos anteriores ja fechados.
        // Turno em aberto nao entra (o `Stop` dele ainda nao existe).
        if let Some(s) = &self.session {
            let resume = rex_session::resume_text(
                s.path(),
                self.cfg.session_resume_turns,
                self.cfg.session_resume_chars,
            );
            if !resume.is_empty() {
                metrics.resumed_chars = resume.chars().count();
                system.push_str("\n\n=== HISTORICO DA SESSAO (turnos anteriores, resumo) ===\n");
                system.push_str(&resume);
            }
        }
        if !ant.is_empty() {
            system.push_str("\n\n=== CONTEXTO ANTECIPADO (indice local + web, sem LLM) ===\n");
            system.push_str(&ant.text);
        }

        if !self.extra_prompt.is_empty() {
            system.push_str("\n\n");
            system.push_str(&self.extra_prompt);
        }

        let mut messages: Vec<Message> = vec![Message::system(system)];
        // Memoria entre turnos (ADR-027): a rodada seguinte do mesmo participante
        // ve o que ele mesmo fez antes.
        messages.extend(self.history.iter().cloned());
        messages.push(Message::user(query));
        // Arquivo em estudo (F8.6, ADR-049): observa as entregas do turno e, quando um
        // arquivo passa de 2 leituras e 25% das linhas, materializa o arquivo inteiro
        // em `messages[0]` (imune a compactacao) e estiga os resultados antigos dele.
        let mut study = crate::study::StudyTracker::new(self.cfg.context_budget / 4);
        let mut cov = Coverage::from_grants(&ant.grants);
        // Sinais da volta anterior: alimentam estagnacao (novidade) e maratona (acao).
        let mut had_novelty = true;
        let mut had_action = true;

        // Grants por `tool_call_id`: a cobertura e funcao dos resultados vivos (ADR-005).
        let mut grants_by_call: std::collections::BTreeMap<String, Vec<Grant>> =
            std::collections::BTreeMap::new();
        grants_by_call.insert(SYSTEM_GRANTS.to_string(), ant.grants.clone());

        self.emit(TurnEvent::Anticipated {
            chars: metrics.anticipated_chars,
            files: metrics.anticipated_files,
            web: metrics.anticipated_web,
            actions: metrics.anticipated_actions,
            target: metrics.action_target.clone(),
        });

        loop {
            // 1b) cancelamento pedido pela casca (botao parar)
            if self.cancelled() {
                self.emit(TurnEvent::Stopped {
                    reason: "cancelado".to_string(),
                });
                return Ok(TurnOutcome {
                    answer: "turno cancelado pelo usuario".to_string(),
                    stop: StopReason::Cancelled,
                    metrics: finish(metrics, &meter),
                });
            }

            // 2) tetos (teto total, max_turns, estagnacao, maratona)
            if let Some(stop) = meter.step(&limits, had_novelty, had_action) {
                self.emit(TurnEvent::Stopped {
                    reason: stop.message().to_string(),
                });
                return Ok(TurnOutcome {
                    answer: stop.message().to_string(),
                    stop,
                    metrics: finish(metrics, &meter),
                });
            }
            self.emit(TurnEvent::RoundStarted {
                round: meter.rounds,
            });

            // 3) compactacao antes de chamar o modelo
            //
            // Com o indice vivo (ADR-036), o stub ganha a linha-ancora **estrutural**:
            // quais simbolos o indice conhece na faixa de linhas que foi entregue.
            // A volta em curso nao e' tocada: o que o modelo ainda nao leu (resultado
            // das ferramentas desta volta e os argumentos que ele acabou de emitir)
            // fica inteiro (F8.3, ADR-045).
            let opts = CompactOptions {
                proteger_desde: current_round_start(&messages),
                // Pins (F8.4, ADR-047): o arquivo em estudo nao e' estigado.
                pin_files: rex_budget::compaction::PIN_FILES,
                pin_file_results: rex_budget::compaction::PIN_FILE_RESULTS,
                // Teto de chars pinados = fracao do orcamento (nunca menos que 1 arquivo).
                pin_file_chars: (self.cfg.context_budget
                    / rex_budget::compaction::PIN_CHARS_DIVISOR)
                    .max(4_000),
                // Segunda regua (F8.5, ADR-048): o teto de chars do turno vale de verdade.
                context_budget: self.cfg.context_budget,
                ..CompactOptions::default()
            };
            let comp = match &self.index {
                Some(handle) => {
                    let supported = SupportedStructure(handle);
                    compact_history_opts(
                        &mut messages,
                        self.cfg.tool_keep_full,
                        self.cfg.compaction_slack,
                        &supported,
                        opts,
                    )
                }
                None => compact_history_opts(
                    &mut messages,
                    self.cfg.tool_keep_full,
                    self.cfg.compaction_slack,
                    &rex_budget::compaction::NoStructure,
                    opts,
                ),
            };
            if comp.stub_args_calls > 0 {
                meter.count_arg_stubs(comp.stub_args_calls, comp.stub_args_chars);
            }
            if comp.pinned > 0 || comp.budget_freed > 0 {
                meter.count_pins_and_budget(comp.pinned, comp.budget_freed);
            }
            let dropped = comp.dropped;
            if dropped > 0 {
                meter.count_compaction(dropped, comp.anchor_lines, comp.structural_lines);
                self.emit(TurnEvent::Compacted {
                    dropped,
                    anchors: comp.anchor_lines,
                    structural: comp.structural_lines,
                });
                // estigar resultado descarta o grant: a cobertura e reconstruida
                cov = live_coverage(&messages, &grants_by_call);
            }

            // 4) chamada ao modelo
            //
            // F8.5 (ADR-048): mede o prompt que **de fato** vai ser enviado. E' a
            // unica forma de responder "a compactacao esta funcionando?": os contadores
            // de compactacao dizem quantas coisas sairam, nao quao grande ficou a janela.
            meter.count_context_chars(rex_budget::compaction::history_chars(&messages));
            let req = LlmRequest {
                messages: messages.clone(),
                tools: self.tool_specs(),
                max_output_tokens: self.cfg.max_output_tokens,
                model: self.cfg.model.clone(),
                // F8.9 (ADR-052): pede cache do prefixo estavel ao provedor.
                cache_system: true,
            };
            let resp = match self.llm.complete(&req) {
                Ok(r) => r,
                Err(e) => {
                    return Ok(TurnOutcome {
                        answer: format!("erro do modelo: {e}"),
                        stop: StopReason::LlmError,
                        metrics: finish(metrics, &meter),
                    })
                }
            };
            meter.count_model_call(
                resp.usage.prompt_tokens,
                resp.usage.completion_tokens,
                resp.usage.cached_tokens,
            );

            // 5) sem ferramenta = turno concluido
            if resp.tool_calls.is_empty() {
                messages.push(Message::assistant(resp.content.clone(), Vec::new()));
                return Ok(TurnOutcome {
                    answer: resp.content,
                    stop: StopReason::Completed,
                    metrics: finish(metrics, &meter),
                });
            }

            // 6) executa as ferramentas da volta e devolve os resultados
            messages.push(Message::assistant(
                resp.content.clone(),
                resp.tool_calls.clone(),
            ));
            let mut any_novelty = false;
            let mut any_action = false;
            for call in &resp.tool_calls {
                // Releitura de faixa ja compactada (ADR-037): os argumentos ficam os
                // mesmos, mas a faixa e ampliada ate o simbolo inteiro que o indice
                // conhece ali - o modelo recebe a funcao completa de uma vez.
                let call = &self.widen_reread(&messages, call, &mut metrics);
                self.emit(TurnEvent::ToolCalled {
                    round: meter.rounds,
                    name: call.name.clone(),
                    args_chars: call.args.to_string().len(),
                });
                let out = self.run_cached(call, &cov, cache, &mut metrics);
                // Memoria nivel 2 (F8.8, ADR-051): o que o turno tocou vai para a
                // nota de sessao. So caminhos de disco -- `web_fetch` nao e' arquivo.
                self.touched.extend(touched_paths(&call.name, &call.args));
                if let Some(s) = &self.session {
                    // Auditoria (ADR-024): a chamada e o arquivo-alvo vao para o .jsonl.
                    let target = call.args.get("path").and_then(|v| v.as_str());
                    let _ = s.tool(
                        meter.rounds,
                        &call.name,
                        target,
                        out.content.chars().count(),
                        out.blocked,
                        out.action,
                    );
                }
                if out.action {
                    // Invalidação fina (F8.2): só o que a ação tocou sai do cache.
                    // Antes, qualquer ação limpava o cache inteiro e o turno seguinte
                    // pagava disco/rede de novo por arquivos que ninguém mexeu.
                    invalidate_for(&call.name, &call.args, cache);
                }
                if !out.grants.is_empty() {
                    grants_by_call.insert(call.id.clone(), out.grants.clone());
                }
                metrics.tool_calls += 1;
                if call.name == "send_message" || call.name == "read_messages" {
                    // Canal coordena, mas nao e progresso: quem decide isso e a equipe.
                    metrics.channel_calls += 1;
                }
                if out.blocked {
                    metrics.tool_blocked += 1;
                }
                self.emit(TurnEvent::ToolDone {
                    round: meter.rounds,
                    name: call.name.clone(),
                    blocked: out.blocked,
                    novelty: out.novelty,
                    action: out.action,
                    chars: out.content.chars().count(),
                });
                any_novelty |= out.novelty;
                any_action |= out.action;
                for g in &out.grants {
                    cov.record(&g.key, g.from, g.to, g.total);
                }
                // F8.6: as entregas desta leitura alimentam o "arquivo em estudo".
                study.observe(&out.grants);
                messages.push(Message::tool(call.id.clone(), out.content));
            }
            had_novelty = any_novelty;
            had_action = any_action;

            // F8.6 (ADR-049): o arquivo que o modelo esta estudando entra INTEIRO em
            // `messages[0]` (imune a compactacao). As leituras em subfaixa param de
            // custar uma volta cada: o texto ja esta na janela, e o resultado antigo
            // daquele arquivo vira stub na proxima compactacao (deixa de viajar duas
            // vezes). Fica antes da checagem de tetos para o modelo ja' ver o bloco
            // na volta seguinte, e nunca depois da chamada ao modelo.
            for path in study.take_ready() {
                let Some(handle) = &self.index else { continue };
                let total = handle
                    .read(|idx| idx.files.iter().find(|f| f.path == path).map(|f| f.lines))
                    .unwrap_or(0);
                let full = std::fs::read_to_string(self.cfg.workspace.join(&path)).ok();
                let Some(text) = full else { continue };
                let bloco = crate::study::block(&path, &text, total);
                if !study.spend(bloco.chars().count()) {
                    continue; // nao cabe no orcamento do turno
                }
                if !study.mark_injected(&path) {
                    continue;
                }
                messages[0].content.push_str(&bloco);
                metrics.studied_files += 1;
                metrics.studied_chars += bloco.chars().count();
            }
        }
    }

    /// Releitura de faixa ja compactada (F7.20/F7.21, ADR-037/ADR-038).
    ///
    /// Se a chamada repete os argumentos de um resultado que a compactacao estigou,
    /// consulta o indice e **amplia a faixa ate o simbolo inteiro**. Sem indice (ou
    /// sem simbolo cortado) a chamada segue intacta - o caminho antigo continua
    /// valendo, e o gate de cobertura decide como sempre.
    ///
    /// Vale para `read_file` de topo e para `read_file` **dentro de um `batch`**: no
    /// batch os argumentos do item sao reescritos ali mesmo, sem mexer em ids, ordem
    /// nem ondas; item com `depends_on` fica de fora (ADR-038).
    fn widen_reread(
        &self,
        messages: &[Message],
        call: &ToolCall,
        metrics: &mut Metrics,
    ) -> ToolCall {
        let Some(handle) = &self.index else {
            return call.clone();
        };
        // Consulta ao indice em memoria, sob lock: uma funcao so, usada pelos dois
        // caminhos (chamada de topo e item de batch).
        let ask = |key: &QueryKey| handle.read(|idx| rex_index::structure::answer(idx, key));

        if call.name == "batch" {
            let (args, quantos, extra) = crate::reread::widen_batch(messages, &call.args, &ask);
            if quantos == 0 {
                return call.clone();
            }
            metrics.reread_resolved += quantos;
            metrics.reread_extra_lines += extra;
            return ToolCall {
                args,
                ..call.clone()
            };
        }

        if call.name == "read_files" {
            // Leitura agrupada: cada entrada de `paths` e ampliada no lugar dela (F7.24).
            let (args, quantos, extra) =
                crate::reread::widen_read_files(messages, &call.args, &ask);
            if quantos == 0 {
                return call.clone();
            }
            metrics.reread_resolved += quantos;
            metrics.reread_extra_lines += extra;
            return ToolCall {
                args,
                ..call.clone()
            };
        }
        let Some(w) = crate::reread::widen_call(messages, call, &ask) else {
            return call.clone();
        };
        metrics.reread_resolved += 1;
        metrics.reread_extra_lines += w.extra_lines();
        ToolCall {
            args: w.args,
            ..call.clone()
        }
    }
    /// Despacha com cache por argumento canonico + **versao do disco** (ADR-016, ADR-046).
    ///
    /// So ferramentas puras entram (`cache::is_cacheable`). O `get` confere a impressao
    /// digital `(mtime, size)` dos arquivos que a chamada leu: disco igual = hit (zero
    /// disco/rede), disco mudado = miss (re-executa). A acao que veio antes deste ponto
    /// ja invalidou o que tocou (ver `invalidate_for`).
    fn run_cached(
        &self,
        call: &ToolCall,
        cov: &Coverage,
        cache: &mut ToolCache,
        metrics: &mut Metrics,
    ) -> ToolOutput {
        if !cache::is_cacheable(&call.name) {
            return rex_tools::tools::dispatch(&self.tools, &call.name, &call.args, cov);
        }
        let key = cache::key(&call.name, &call.args);
        let ws = self.cfg.workspace.clone();
        if let Some(cached) = cache.get_fresh(&key, &|p| stamp_of(&ws, p)) {
            metrics.tool_cache_hits += 1;
            return ToolCache::hit(cached);
        }
        let out = rex_tools::tools::dispatch(&self.tools, &call.name, &call.args, cov);
        // A versao gravada e' a de AGORA (depois da leitura): e' o que aquele texto
        // descreve. `web_fetch` nao e' do disco: a versao e' o proprio argumento.
        let stamps: Vec<(String, cache::Stamp)> = if cache::is_disk_tool(&call.name) {
            touched_paths(&call.name, &call.args)
                .into_iter()
                .filter_map(|p| stamp_of(&ws, &p).map(|s| (p, s)))
                .collect()
        } else {
            Vec::new()
        };
        cache.insert(key, &out, stamps);
        out
    }
}

/// Chave sintetica para os grants que vieram da antecipacao (`messages[0]`).
pub const SYSTEM_GRANTS: &str = "__system__";

/// Consulta estrutural ao indice do turno (ADR-036).
///
/// Le o indice **em memoria** (sem refresh): o `refresh()` do topo do turno ja
/// rodou, e re-varrer a cada compactacao custaria disco no meio de uma volta. Um
/// arquivo criado ontem e lido hoje esta na memoria; o que nasceu depois do
/// `refresh()` (escrita do proprio turno) fica sem linha estrutural - e a mesma
/// politica do cache do turno, que e limpo a cada acao (ADR-016).
pub struct SupportedStructure<'a>(pub &'a Arc<IndexHandle>);

impl CompactStructure for SupportedStructure<'_> {
    fn answer(&self, key: &QueryKey) -> rex_core::structure::QueryAnswer {
        // Com o grafo junto: o stub ganha o **papel** do simbolo (ADR-039).
        self.0
            .read_graph(|idx, graph| rex_index::structure::answer_with(idx, graph, key))
    }
}

/// Reconstroi a cobertura a partir dos resultados **vivos**: cada `role: tool` nao
/// estigado contribui com os grants da chamada que o produziu (ADR-005).
pub fn live_coverage(
    messages: &[Message],
    grants_by_call: &std::collections::BTreeMap<String, Vec<Grant>>,
) -> Coverage {
    let mut all: Vec<Grant> = grants_by_call
        .get(SYSTEM_GRANTS)
        .cloned()
        .unwrap_or_default();
    for msg in messages {
        if msg.role != Role::Tool || msg.compacted {
            continue;
        }
        if let Some(id) = msg.tool_call_id.as_deref() {
            if let Some(gs) = grants_by_call.get(id) {
                all.extend(gs.iter().cloned());
            }
        }
    }
    Coverage::from_grants(&all)
}

fn finish(mut metrics: Metrics, meter: &BudgetMeter) -> Metrics {
    metrics.rounds = meter.rounds;
    metrics.model_calls = meter.model_calls;
    metrics.prompt_tokens = meter.prompt_tokens;
    metrics.completion_tokens = meter.completion_tokens;
    metrics.prompt_cache_hits = meter.cached_tokens;
    metrics.compacted_results = meter.compacted_results;
    metrics.compacted_anchors = meter.compacted_anchors;
    metrics.compacted_structural = meter.compacted_structural;
    metrics.compacted_args = meter.compacted_args;
    metrics.compacted_args_chars = meter.compacted_args_chars;
    metrics.pinned_results = meter.pinned_results;
    metrics.budget_freed_chars = meter.budget_freed_chars;
    metrics.context_chars_peak = meter.context_chars_peak;
    metrics
}

/// Helper publico para registrar grants vivos (usado por testes e pelo `rex-cli`).
pub fn grant_records(grants: &[rex_core::Grant]) -> Vec<GrantRecord> {
    grants
        .iter()
        .map(|g| GrantRecord::new(g.key.clone(), g.from, g.to, g.total))
        .collect()
}

/// Caminhos do disco que a chamada leu (para gravar a versao no cache, F8.2).
///
/// `read_file`/`list_files`: o `path` (ou `.`). `read_files`: cada item de `paths`.
/// `search_text`: o `path` varrido (a busca depende de TODOS os arquivos da pasta,
/// entao a versao e' a da pasta — um arquivo novo dentro dela invalida a busca).
/// Nome desconhecido: nada.
fn touched_paths(name: &str, args: &serde_json::Value) -> Vec<String> {
    match name {
        "read_files" => args
            .get("paths")
            .and_then(|v| v.as_array())
            .map(|items| {
                items
                    .iter()
                    .filter_map(|v| v.as_str())
                    .map(|s| s.to_string())
                    .collect()
            })
            .unwrap_or_default(),
        "read_file" | "list_files" | "search_text" => args
            .get("path")
            .and_then(|v| v.as_str())
            .map(|s| vec![s.to_string()])
            .unwrap_or_else(|| vec![".".to_string()]),
        _ => Vec::new(),
    }
}

/// Impressao digital atual de um caminho do workspace (`None` = nao existe).
///
/// `(mtime_ms, size)`: um `stat`, sem ler o conteudo. Caminho relativo e' resolvido
/// contra o workspace; diretorio tambem tem versao (para `list_files`/`search_text`).
fn stamp_of(workspace: &std::path::Path, path: &str) -> Option<rex_tools::cache::Stamp> {
    let full = if std::path::Path::new(path).is_absolute() {
        std::path::PathBuf::from(path)
    } else {
        workspace.join(path)
    };
    let meta = std::fs::metadata(&full).ok()?;
    let mtime = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);
    Some((mtime, meta.len()))
}

/// Invalida no cache so o que a acao tocou (F8.2).
///
/// - `write_file`/`edit_file`: derruba o caminho escrito e nada mais;
/// - `run_command`: o comando pode ter mexido em qualquer arquivo — derruba tudo que
///   veio do disco e preserva `web_fetch` (a rede nao muda por comando local);
/// - `batch`: derruba o que cada item tocou (nao o cache inteiro);
/// - qualquer outra acao: derruba o disco inteiro (conservador).
fn invalidate_for(name: &str, args: &serde_json::Value, cache: &mut rex_tools::cache::ToolCache) {
    let path_of = |a: &serde_json::Value| -> Option<String> {
        a.get("path").and_then(|v| v.as_str()).map(|s| s.to_string())
    };
    match name {
        "write_file" | "edit_file" => {
            if let Some(p) = path_of(args) {
                cache.invalidate_path(&p);
            } else {
                cache.invalidate_disk();
            }
        }
        "run_command" => {
            cache.invalidate_disk();
        }
        "batch" => {
            let mut any = false;
            if let Some(items) = args.get("calls").and_then(|v| v.as_array()) {
                for item in items {
                    let tool = item.get("tool").and_then(|v| v.as_str()).unwrap_or("");
                    let a = item.get("args").unwrap_or(&serde_json::Value::Null);
                    match tool {
                        "write_file" | "edit_file" => {
                            if let Some(p) = path_of(a) {
                                cache.invalidate_path(&p);
                                any = true;
                            }
                        }
                        "run_command" => {
                            cache.invalidate_disk();
                            any = true;
                        }
                        _ => {}
                    }
                }
            }
            if !any {
                cache.invalidate_disk();
            }
        }
        _ => {
            cache.invalidate_disk();
        }
    }
}
