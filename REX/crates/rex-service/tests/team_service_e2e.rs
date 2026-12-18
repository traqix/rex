//! Equipe pela casca (F7.13): o `TurnService` orquestra os papeis, o stream de
//! eventos sai pelo MESMO canal do turno simples e a sessao de cada participante
//! vai para o disco sob a sessao da janela.
//!
//! O que se prova: (a) o progresso chega em `team_round`/`team_message`/`team_agent`,
//! (b) a equipe respeita "um trabalho por vez" como o turno simples, (c) o relatorio
//! traz o que a janela mostra (roster, respostas, parada) e (d) o `.jsonl` de cada
//! participante existe com o nome `<base>-equipe-<nome>`.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use rex_agent::TurnEvent;
use rex_core::{LlmClient, LlmRequest, LlmResponse, RexConfig, RexResult, ToolCall};
use rex_llm::ScriptedLlm;
use rex_service::{LlmSource, TurnService};
use rex_tools::FakeShell;

/// Modelo roteirizado que grava o prompt recebido (para provar que o contrato do
/// canal chegou ao system prompt de cada participante).
struct Gravador {
    fila: Mutex<Vec<LlmResponse>>,
    prompts: Arc<Mutex<Vec<String>>>,
}

impl LlmClient for Gravador {
    fn complete(&self, req: &LlmRequest) -> RexResult<LlmResponse> {
        let todo = req
            .messages
            .iter()
            .map(|m| m.content.as_str())
            .collect::<Vec<_>>()
            .join("\n");
        self.prompts.lock().unwrap().push(todo);
        let mut fila = self.fila.lock().unwrap();
        if fila.is_empty() {
            return Ok(LlmResponse::default());
        }
        Ok(fila.remove(0))
    }
}

/// `LlmSource` que entrega um roteiro por nome de participante.
fn source(
    roteiros: Vec<(&'static str, Vec<LlmResponse>)>,
) -> (Arc<dyn LlmSource>, Arc<Mutex<Vec<String>>>) {
    let prompts = Arc::new(Mutex::new(Vec::new()));
    let roteiros: Vec<(String, Vec<LlmResponse>)> = roteiros
        .into_iter()
        .map(|(n, s)| (n.to_string(), s))
        .collect();
    let prompts_na_fabrica = Arc::clone(&prompts);
    let f = move || -> Box<dyn LlmClient> {
        // Sem o nome do participante aqui, todos recebem o mesmo roteiro: o
        // `LlmSource` nao conhece o nome (so o `LlmFactory` conhece). Para o
        // teste basta que cada agente tenha a SUA fila; por isso a fabrica
        // consome a primeira fila nao vazia.
        let fila = roteiros
            .iter()
            .find(|(_, s)| !s.is_empty())
            .map(|(_, s)| s.clone())
            .unwrap_or_default();
        Box::new(Gravador {
            fila: Mutex::new(fila),
            prompts: Arc::clone(&prompts_na_fabrica),
        })
    };
    (Arc::new(f), prompts)
}

fn workspace(nome: &str) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("rex-team-svc-{nome}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn resposta(calls: Vec<ToolCall>) -> LlmResponse {
    ScriptedLlm::tool_turn("", calls)
}

#[test]
fn run_team_emite_eventos_de_equipe_e_devolve_o_relatorio() {
    let dir = workspace("stream");
    let cfg = RexConfig::new(&dir);
    // Cada participante: uma volta com `send_message` + uma resposta final.
    let (llm, _prompts) = source(vec![(
        "dev",
        vec![
            resposta(vec![ToolCall {
                id: "c1".into(),
                name: "send_message".into(),
                args: serde_json::json!({
                    "to": ["revisor"],
                    "kind": "handoff",
                    "content": "escrevi notas.md, revise"
                }),
            }]),
            ScriptedLlm::answer("implementei e avisei"),
            ScriptedLlm::answer("nada mais a fazer"),
        ],
    )]);
    let svc = TurnService::new(cfg, llm, Arc::new(FakeShell::ok("ok")));

    let seen = Arc::new(Mutex::new(Vec::<String>::new()));
    let bag = Arc::clone(&seen);
    let report = svc
        .run_team(
            "escreva notas.md e peca revisao",
            TurnService::default_roster(),
            Some(2),
            move |ev: &TurnEvent| {
                bag.lock().unwrap().push(format!("{ev:?}"));
            },
        )
        .expect("equipe");

    assert_eq!(
        report.roster,
        vec!["dev".to_string(), "revisor".to_string()]
    );
    assert_eq!(report.stop, "completed", "{:?}", report.stop);
    assert_eq!(
        report.rounds, 2,
        "rodada 1 todos, rodada 2 so quem tem mensagem"
    );
    assert_eq!(report.answers.len(), 2);
    assert!(
        report.transcript.contains("handoff"),
        "canal sem o handoff: {}",
        report.transcript
    );
    assert!(report.events >= 4, "eventos={}", report.events);
    assert_eq!(
        svc.running_flag().load(Ordering::SeqCst),
        false,
        "o servico tem de voltar a ocioso depois da equipe"
    );

    let vistos = seen.lock().unwrap();
    assert!(
        vistos.iter().any(|e| e.contains("TeamRound")),
        "faltou evento de rodada: {vistos:?}"
    );
    assert!(
        vistos.iter().any(|e| e.contains("TeamMessage")),
        "faltou evento de mensagem: {vistos:?}"
    );
    assert!(
        vistos.iter().any(|e| e.contains("TeamAgent")),
        "faltou evento de agente: {vistos:?}"
    );
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn equipe_respeita_um_trabalho_por_vez() {
    let dir = workspace("ocupado");
    let cfg = RexConfig::new(&dir);
    let (llm, _p) = source(vec![]);
    let svc = TurnService::new(cfg, llm, Arc::new(FakeShell::ok("ok")));
    // Simula um turno em andamento (mesma flag que o `run_turn` usa).
    svc.running_flag().store(true, Ordering::SeqCst);

    let err = svc
        .run_team("x", TurnService::default_roster(), None, |_| {})
        .expect_err("nao deveria aceitar equipe com turno em andamento")
        .to_string();
    assert!(err.contains("turno em andamento"), "{err}");
    svc.running_flag().store(false, Ordering::SeqCst);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn equipe_grava_a_sessao_de_cada_participante() {
    let dir = workspace("sessao");
    let mut cfg = RexConfig::new(&dir);
    cfg.sessions_enabled = true;
    let (llm, _prompts) = source(vec![
        ("dev", vec![ScriptedLlm::answer("feito pelo dev")]),
        ("revisor", vec![ScriptedLlm::answer("revisado")]),
    ]);
    let svc = TurnService::new(cfg, llm, Arc::new(FakeShell::ok("ok")));
    svc.new_session(Some("1700000000000-1"));

    let report = svc
        .run_team("faça algo", TurnService::default_roster(), Some(1), |_| {})
        .expect("equipe");

    let base = report.session.clone().expect("sessao base");
    assert!(base.contains("equipe"), "sessao base: {base}");
    // Um `.jsonl` por participante, nomeado `<base>-<nome>`.
    for nome in &report.roster {
        let path = rex_session::Session::path_of(&dir, &format!("{base}-{nome}"));
        assert!(
            path.exists(),
            "faltou a sessao do {nome}: {}",
            path.display()
        );
        let texto = std::fs::read_to_string(&path).unwrap();
        assert!(texto.contains("\"kind\":\"header\""), "sem header: {texto}");
    }
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn eventos_da_equipe_chegam_com_o_nome_de_quem_falou() {
    let dir = workspace("nomeado");
    let cfg = RexConfig::new(&dir);
    let (llm, _p) = source(vec![
        ("dev", vec![ScriptedLlm::answer("sou o dev")]),
        ("revisor", vec![ScriptedLlm::answer("sou o revisor")]),
    ]);
    let svc = TurnService::new(cfg, llm, Arc::new(FakeShell::ok("ok")));

    let nomes = Arc::new(Mutex::new(Vec::<String>::new()));
    let bag = Arc::clone(&nomes);
    let _ = svc
        .run_team(
            "quem sou eu",
            TurnService::default_roster(),
            Some(1),
            move |ev| {
                if let TurnEvent::TeamAgent { agent, .. } = ev {
                    bag.lock().unwrap().push(agent.clone());
                }
            },
        )
        .expect("equipe");

    let nomes = nomes.lock().unwrap();
    assert!(nomes.contains(&"dev".to_string()), "{nomes:?}");
    assert!(nomes.contains(&"revisor".to_string()), "{nomes:?}");
    let _ = std::fs::remove_dir_all(&dir);
}

/// Contador de eventos para provar que o stream nao e engolido quando a equipe
/// fecha sem conversa nenhuma.
#[test]
fn equipe_sem_conversa_termina_em_uma_rodada() {
    let dir = workspace("silenciosa");
    let cfg = RexConfig::new(&dir);
    let (llm, _p) = source(vec![
        ("dev", vec![ScriptedLlm::answer("nada a fazer")]),
        ("revisor", vec![ScriptedLlm::answer("nada a fazer")]),
    ]);
    let svc = TurnService::new(cfg, llm, Arc::new(FakeShell::ok("ok")));
    let contagem = Arc::new(AtomicUsize::new(0));
    let c = Arc::clone(&contagem);

    let report = svc
        .run_team(
            "so responda",
            TurnService::default_roster(),
            None,
            move |_| {
                c.fetch_add(1, Ordering::SeqCst);
            },
        )
        .expect("equipe");

    assert_eq!(report.stop, "completed", "{}", report.transcript);
    assert_eq!(
        report.rounds, 1,
        "sem mensagem, ninguem e acordado na 2a rodada"
    );
    assert_eq!(report.turns, 2, "dois participantes na rodada 1");
    assert!(
        contagem.load(Ordering::SeqCst) >= 1,
        "nenhum evento emitido"
    );
    let _ = std::fs::remove_dir_all(&dir);
}
