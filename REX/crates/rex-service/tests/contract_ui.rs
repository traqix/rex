//! Contrato entre o Rust e o front da janela (`apps/ui/main.js`).
//!
//! O front le campos por nome (`ev.kind`, `m.rounds`, `report.answer`, `st.files`...).
//! Se um `#[serde(rename)]` ou um nome de campo mudar, o JS quebra **sem** erro de
//! compilacao. Entao aqui o teste le o JS de verdade e exige que todo `prefixo.campo`
//! citado exista no JSON que o Rust produz - e que nao haja campo sobrando no switch.

use std::collections::BTreeSet;

use rex_agent::{Metrics, TurnEvent};
use rex_budget::meter::StopReason;
use rex_service::{AgentAnswer, IndexStatus, Level, RoleInfo, SessionInfo, TeamReport, TurnReport};

/// O front como esta no disco (nao uma copia: se mudar, o teste ve).
const MAIN_JS: &str = include_str!("../../../apps/ui/main.js");

/// Linhas que nao sao comentario `//` (evita casar nomes citados em prosa).
fn linhas_ativas() -> impl Iterator<Item = &'static str> {
    MAIN_JS
        .lines()
        .filter(|l| !l.trim_start().starts_with("//"))
}

/// Todos os `prefixo.campo` citados no JS (com fronteira de palavra antes do prefixo,
/// senao `m.` casaria com `form.` e `st.` com `test.`).
fn campos_do_front(prefixo: &str) -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    for linha in linhas_ativas() {
        let mut resto = linha;
        while let Some(pos) = resto.find(prefixo) {
            let antes = resto[..pos].chars().next_back();
            let fronteira = match antes {
                Some(c) => !(c.is_alphanumeric() || c == '_' || c == '.'),
                None => true,
            };
            resto = &resto[pos + prefixo.len()..];
            if !fronteira {
                continue;
            }
            let nome: String = resto
                .chars()
                .take_while(|c| c.is_alphanumeric() || *c == '_')
                .collect();
            if !nome.is_empty() {
                out.insert(nome);
            }
        }
    }
    out
}

/// Os `case "..."` do `switch (ev.kind)`.
fn kinds_do_switch() -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    for linha in linhas_ativas() {
        let mut resto = linha;
        while let Some(pos) = resto.find("case \"") {
            resto = &resto[pos + 6..];
            let nome: String = resto.chars().take_while(|c| *c != '"').collect();
            out.insert(nome);
        }
    }
    out
}

/// Todos os eventos, um por variante (mantido em sincronia com `TurnEvent`).
fn todos_os_eventos() -> Vec<TurnEvent> {
    vec![
        TurnEvent::Anticipated {
            chars: 10,
            files: 1,
            web: 0,
            actions: 2,
            target: Some("notas.md".into()),
        },
        TurnEvent::RoundStarted { round: 1 },
        TurnEvent::Compacted {
            dropped: 2,
            anchors: 4,
            structural: 1,
        },
        TurnEvent::ToolCalled {
            round: 1,
            name: "read_file".into(),
            args_chars: 12,
        },
        TurnEvent::ToolDone {
            round: 1,
            name: "read_file".into(),
            blocked: false,
            novelty: true,
            action: false,
            chars: 40,
        },
        TurnEvent::Stopped {
            reason: "completed".into(),
        },
        TurnEvent::ApprovalRequested {
            id: "ap-1".into(),
            what: "command".into(),
            summary: "comando destrutivo: rm recursivo".into(),
            detail: "rm -rf build".into(),
        },
        TurnEvent::TeamRound {
            round: 1,
            active: vec!["dev".into(), "revisor".into()],
        },
        TurnEvent::TeamMessage {
            id: 7,
            from: "dev".into(),
            to: vec!["revisor".into()],
            msg_kind: "handoff".into(),
            chars: 42,
        },
        TurnEvent::TeamAgent {
            agent: "dev".into(),
            inner: Box::new(TurnEvent::RoundStarted { round: 1 }),
        },
    ]
}

#[test]
fn todo_campo_de_evento_lido_pelo_front_existe_no_json() {
    let mut chaves = BTreeSet::new();
    for ev in todos_os_eventos() {
        let v = serde_json::to_value(&ev).expect("evento serializa");
        for k in v.as_object().expect("objeto").keys() {
            chaves.insert(k.clone());
        }
    }

    let usados = campos_do_front("ev.");
    assert!(usados.len() >= 8, "leitura do JS parece vazia: {usados:?}");
    for campo in &usados {
        assert!(
            chaves.contains(campo),
            "main.js le `ev.{campo}` mas TurnEvent nao serializa esse campo (chaves: {chaves:?})"
        );
    }
    // `kind` e o discriminante injetado pelo serde (`tag = "kind"`).
    assert!(chaves.contains("kind"), "falta o tag `kind`: {chaves:?}");
}

#[test]
fn o_switch_do_front_cobre_exatamente_as_variantes() {
    let mut do_rust = BTreeSet::new();
    for ev in todos_os_eventos() {
        let v = serde_json::to_value(&ev).expect("evento serializa");
        do_rust.insert(v["kind"].as_str().expect("kind string").to_string());
    }
    let do_js = kinds_do_switch();
    assert_eq!(
        do_js, do_rust,
        "o switch de describe(ev) divergiu das variantes de TurnEvent"
    );
}

#[test]
fn metricas_lidas_pelo_painel_existem_em_metrics() {
    let json = serde_json::to_value(Metrics::default()).expect("metrics serializa");
    let chaves: BTreeSet<&str> = json
        .as_object()
        .unwrap()
        .keys()
        .map(|s| s.as_str())
        .collect();
    let usados = campos_do_front("m.");
    assert!(usados.len() >= 7, "leitura do JS parece vazia: {usados:?}");
    for campo in &usados {
        assert!(
            chaves.contains(campo.as_str()),
            "main.js le `m.{campo}` mas Metrics nao tem esse campo (tem: {chaves:?})"
        );
    }
}

#[test]
fn relatorio_do_turno_tem_os_campos_que_a_janela_mostra() {
    let report = TurnReport {
        answer: "pronto".into(),
        stop: StopReason::Completed,
        metrics: Metrics::default(),
        events: 3,
        session: Some("1750000000000-1".into()),
    };
    let json = serde_json::to_value(&report).expect("report serializa");
    let chaves: BTreeSet<&str> = json
        .as_object()
        .unwrap()
        .keys()
        .map(|s| s.as_str())
        .collect();
    for campo in &campos_do_front("report.") {
        assert!(
            chaves.contains(campo.as_str()),
            "main.js le `report.{campo}` mas TurnReport nao tem (tem: {chaves:?})"
        );
    }
    // O que a janela imprime direto: `report.stop` e string, nao objeto.
    assert_eq!(json["stop"], serde_json::json!("completed"));
    assert_eq!(json["answer"], serde_json::json!("pronto"));
    assert_eq!(json["events"], serde_json::json!(3));
}

#[test]
fn status_do_indice_bate_com_o_painel() {
    let json = serde_json::to_value(IndexStatus::default()).expect("index_status serializa");
    let chaves: BTreeSet<&str> = json
        .as_object()
        .unwrap()
        .keys()
        .map(|s| s.as_str())
        .collect();
    let usados = campos_do_front("st.");
    assert!(usados.len() >= 3, "leitura do JS parece vazia: {usados:?}");
    for campo in &usados {
        assert!(
            chaves.contains(campo.as_str()),
            "main.js le `st.{campo}` mas IndexStatus nao tem (tem: {chaves:?})"
        );
    }
}

/// O relatorio da equipe (`TeamReport`) e consumido pela janela pelo comando
/// `run_team`: os campos que o front le (`team.*`) tem de existir no JSON.
#[test]
fn relatorio_da_equipe_tem_os_campos_que_a_janela_mostra() {
    let report = TeamReport {
        task: "t".into(),
        rounds: 2,
        stop: "completed".into(),
        transcript: "(canal vazio)".into(),
        answers: vec![AgentAnswer {
            agent: "dev".into(),
            answer: "feito".into(),
            stop: "completed".into(),
        }],
        roster: vec!["dev".into(), "revisor".into()],
        turns: 3,
        model_calls: 4,
        tool_calls: 5,
        prompt_tokens: 6,
        completion_tokens: 7,
        session: Some("1750000000000-1-equipe".into()),
        events: 8,
    };
    let json = serde_json::to_value(&report).expect("team report serializa");
    let chaves: BTreeSet<&str> = json
        .as_object()
        .unwrap()
        .keys()
        .map(|s| s.as_str())
        .collect();
    let usados = campos_do_front("team.");
    for campo in &usados {
        assert!(
            chaves.contains(campo.as_str()),
            "main.js le `team.{campo}` mas TeamReport nao tem (tem: {chaves:?})"
        );
    }
    // O que a janela imprime direto: `team.stop` e string, `team.answers[i].agent`.
    assert_eq!(json["stop"], serde_json::json!("completed"));
    assert_eq!(json["answers"][0]["agent"], serde_json::json!("dev"));
    assert_eq!(json["roster"][1], serde_json::json!("revisor"));
}

/// Seletor de sessoes da janela (ADR-030): o front monta o `<option>` com `sess.id`,
/// `sess.turns`, `sess.last_stop` e `sess.last_query` — todos tem de existir no
/// `SessionInfo` que o comando `sessions` devolve.
#[test]
fn seletor_de_sessoes_bate_com_o_json_do_historico() {
    let info = SessionInfo {
        id: "1700000000000-1".into(),
        turns: 3,
        bytes: 900,
        updated_ms: 1,
        last_query: "leia Cargo.toml".into(),
        last_stop: "completed".into(),
    };
    let json = serde_json::to_value(&info).expect("session info serializa");
    let chaves: BTreeSet<&str> = json
        .as_object()
        .unwrap()
        .keys()
        .map(|s| s.as_str())
        .collect();
    let usados = campos_do_front("sess.");
    assert!(usados.len() >= 4, "leitura do JS parece vazia: {usados:?}");
    for campo in &usados {
        assert!(
            chaves.contains(campo.as_str()),
            "main.js le `sess.{campo}` mas SessionInfo nao tem (tem: {chaves:?})"
        );
    }
    assert_eq!(json["turns"], serde_json::json!(3));
}

/// Seletor de papeis da equipe (ADR-030): `role.name` vira id do checkbox e
/// `role.role`/`role.instructions` viram rotulo e dica.
#[test]
fn seletor_de_papeis_bate_com_o_json_do_roster() {
    let role = RoleInfo {
        name: "dev".into(),
        role: "implementador".into(),
        instructions: "implementa e roda testes".into(),
    };
    let json = serde_json::to_value(&role).expect("role info serializa");
    let chaves: BTreeSet<&str> = json
        .as_object()
        .unwrap()
        .keys()
        .map(|s| s.as_str())
        .collect();
    let usados = campos_do_front("role.");
    assert!(usados.len() >= 3, "leitura do JS parece vazia: {usados:?}");
    for campo in &usados {
        assert!(
            chaves.contains(campo.as_str()),
            "main.js le `role.{campo}` mas RoleInfo nao tem (tem: {chaves:?})"
        );
    }
}

/// Dialogo do diagnostico (ADR-035): o front le `doc.healthy/fails/warns/checks` e,
/// por item, `chk.group/name/value/level/hint` — tudo tem de existir no `Doctor`
/// que o comando `doctor` devolve (o mesmo relatorio do `rex doctor`).
#[test]
fn dialogo_do_doctor_bate_com_o_json_do_diagnostico() {
    let doc = rex_service::diagnose_with(&rex_core::RexConfig::default(), &|_| None);

    let json = serde_json::to_value(&doc).expect("doctor serializa");
    let chaves: BTreeSet<&str> = json
        .as_object()
        .unwrap()
        .keys()
        .map(|s| s.as_str())
        .collect();
    let usados = campos_do_front("doc.");
    assert!(usados.len() >= 4, "leitura do JS parece vazia: {usados:?}");
    for campo in &usados {
        assert!(
            chaves.contains(campo.as_str()),
            "main.js le `doc.{campo}` mas Doctor nao tem (tem: {chaves:?})"
        );
    }

    let item = json["checks"][0].as_object().expect("check e objeto");
    let do_item: BTreeSet<&str> = item.keys().map(|s| s.as_str()).collect();
    let usados_item = campos_do_front("chk.");
    assert!(
        usados_item.len() >= 4,
        "leitura do JS parece vazia: {usados_item:?}"
    );
    for campo in &usados_item {
        assert!(
            do_item.contains(campo.as_str()),
            "main.js le `chk.{campo}` mas Check nao tem (tem: {do_item:?})"
        );
    }

    // O que o dialogo desenha direto: a classe CSS e o `level` serializado
    // (`ok`/`info`/`warn`/`fail` — o `style.css` pinta `.lv.ok`, `.lv.warn`...).
    let niveis: BTreeSet<String> = [Level::Ok, Level::Info, Level::Warn, Level::Fail]
        .iter()
        .map(|l| {
            serde_json::to_value(l)
                .unwrap()
                .as_str()
                .unwrap()
                .to_string()
        })
        .collect();
    assert_eq!(
        niveis,
        ["ok", "info", "warn", "fail"]
            .iter()
            .map(|s| s.to_string())
            .collect()
    );
    assert!(json["healthy"].is_boolean(), "healthy e booleano: {json}");
    assert!(json["fails"].is_number(), "fails e numero: {json}");
    assert!(json["warns"].is_number(), "warns e numero: {json}");
}

/// `report.stop` e exibido como texto: a lista de paradas tem de ser snake_case estavel.
#[test]
fn motivos_de_parada_sao_snake_case_conhecidos() {
    let esperado = [
        (StopReason::Completed, "completed"),
        (StopReason::TurnCeiling, "turn_ceiling"),
        (StopReason::MaxTurns, "max_turns"),
        (StopReason::Stagnation, "stagnation"),
        (StopReason::ReadMarathon, "read_marathon"),
        (StopReason::LlmError, "llm_error"),
        (StopReason::Cancelled, "cancelled"),
    ];
    for (stop, texto) in esperado {
        assert_eq!(
            serde_json::to_value(stop).expect("stop serializa"),
            serde_json::json!(texto)
        );
    }
}
