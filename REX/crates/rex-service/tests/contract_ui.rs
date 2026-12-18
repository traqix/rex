//! Contrato entre o Rust e o front da janela (`apps/ui/src/types/contract.ts`).
//!
//! O front tipado le o JSON por nome (`ev.kind`, `metrics.rounds`, `report.answer`,
//! `status.files`...). Se um `#[serde(rename)]` ou um nome de campo mudar, o TS
//! compila e **quebra em runtime**. Entao aqui o teste le o `contract.ts` de verdade
//! e exige que todo campo declarado nas `interface` exista no JSON que o Rust produz.
//!
//! O `main.js` legado (mantido em `apps/ui/main.js` para o `contract_ui` antigo) nao
//! e mais a fonte da verdade da janela; este arquivo cobre a UI React/TS.

use std::collections::BTreeSet;

use rex_agent::{Metrics, TurnEvent};
use rex_service::{ToolStep, Transcript, Turn};
use rex_budget::meter::StopReason;
use rex_service::{AgentAnswer, IndexStatus, Level, RoleInfo, SessionInfo, TeamReport, TurnReport};

/// O contrato do front como esta no disco (nao uma copia: se mudar, o teste ve).
const CONTRACT_TS: &str = include_str!("../../../apps/ui/src/types/contract.ts");

/// Linhas que nao sao comentario `//` (evita casar nomes citados em prosa).
fn linhas_ativas() -> impl Iterator<Item = &'static str> {
    CONTRACT_TS
        .lines()
        .filter(|l| !l.trim_start().starts_with("//") && !l.trim_start().starts_with("*"))
}

/// Campos declarados numa `interface <nome> { ... }` do `contract.ts`.
fn campos_da_interface(nome: &str) -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    let cabeca = format!("export interface {nome} {{");
    let mut dentro = false;
    let mut profundidade = 0i32;
    for linha in linhas_ativas() {
        if !dentro {
            if linha.trim_start().starts_with(&cabeca) {
                dentro = true;
                profundidade = 1;
            }
            continue;
        }
        profundidade += linha.matches('{').count() as i32;
        profundidade -= linha.matches('}').count() as i32;
        if profundidade <= 0 {
            break;
        }
        let t = linha.trim();
        let Some((campo, _)) = t.split_once(':') else {
            continue;
        };
        if campo.is_empty()
            || campo.contains(' ')
            || campo.contains('(')
            || campo.chars().next().is_none_or(|c| !(c.is_alphabetic() || c == '_'))
        {
            continue;
        }
        out.insert(campo.trim_end_matches('?').to_string());
    }
    out
}

/// Chaves de um objeto JSON (o que o serde de fato emitiu).
fn chaves(json: &serde_json::Value) -> BTreeSet<String> {
    json.as_object()
        .expect("objeto JSON")
        .keys()
        .map(|s| s.to_string())
        .collect()
}

/// Todo campo que o TS declara tem de existir no JSON do Rust.
fn exige_paridade(tipo: &str, ts: &BTreeSet<String>, json: &serde_json::Value) {
    let rust = chaves(json);
    assert!(
        !ts.is_empty(),
        "interface `{tipo}` do contract.ts veio vazia (o parser do teste quebrou?)"
    );
    for campo in ts {
        assert!(
            rust.contains(campo),
            "contract.ts declara `{tipo}.{campo}` mas o Rust nao serializa esse campo (tem: {rust:?})"
        );
    }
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

/// Os `kind: "..."` do tipo uniao `TurnEvent` do `contract.ts`.
///
/// As variantes aparecem tanto em linha propria (`kind: "anticipated";`) quanto
/// inline na uniao (`| { kind: "round_started"; round: number }`), entao a busca
/// e por ocorrencia, nao por inicio de linha.
fn kinds_do_contrato() -> BTreeSet<String> {
    let mut out = BTreeSet::new();
    for linha in linhas_ativas() {
        let mut resto = linha;
        while let Some(pos) = resto.find("kind:") {
            // `msg_kind: string` tambem contem "kind:" — so vale o campo chamado
            // exatamente `kind` (separado por espaco, `|`, `{` ou inicio da linha).
            let anterior = resto[..pos].chars().next_back();
            let campo_proprio = anterior.is_none_or(|c| !(c.is_alphanumeric() || c == '_'));
            let depois = resto[pos + 5..].trim_start();
            let Some(abre) = depois.strip_prefix('"') else {
                resto = &resto[pos + 5..];
                continue;
            };
            if campo_proprio {
                let nome: String = abre.chars().take_while(|c| *c != '"').collect();
                if !nome.is_empty() {
                    out.insert(nome);
                }
            }
            resto = &resto[pos + 5..];
        }
    }
    out
}

#[test]
fn o_tipo_turn_event_cobre_exatamente_as_variantes_do_rust() {
    let mut do_rust = BTreeSet::new();
    let mut chaves_eventos = BTreeSet::new();
    for ev in todos_os_eventos() {
        let v = serde_json::to_value(&ev).expect("evento serializa");
        do_rust.insert(v["kind"].as_str().expect("kind string").to_string());
        for k in v.as_object().expect("objeto").keys() {
            chaves_eventos.insert(k.clone());
        }
    }
    let do_ts = kinds_do_contrato();
    assert_eq!(
        do_ts, do_rust,
        "o tipo TurnEvent do contract.ts divergiu das variantes de TurnEvent do Rust"
    );
    assert!(chaves_eventos.contains("kind"), "falta o tag `kind`");
}

#[test]
fn metricas_do_contract_de_existem_em_metrics() {
    let json = serde_json::to_value(Metrics::default()).expect("metrics serializa");
    exige_paridade("Metrics", &campos_da_interface("Metrics"), &json);

    // Os reviver usados nos graficos da thread precisam existir de verdade.
    let rust = chaves(&json);
    for campo in ["rounds", "tool_calls", "prompt_tokens", "completion_tokens"] {
        assert!(rust.contains(campo), "Metrics perdeu `{campo}` (tem: {rust:?})");
    }
}

#[test]
fn relatorio_do_turno_bate_com_turn_report_do_contract() {
    let report = TurnReport {
        answer: "pronto".into(),
        stop: StopReason::Completed,
        metrics: Metrics::default(),
        events: 3,
        session: Some("1750000000000-1".into()),
    };
    let json = serde_json::to_value(&report).expect("report serializa");
    exige_paridade("TurnReport", &campos_da_interface("TurnReport"), &json);

    // O que a janela imprime direto: `report.stop` e string, nao objeto.
    assert_eq!(json["stop"], serde_json::json!("completed"));
    assert_eq!(json["answer"], serde_json::json!("pronto"));
    assert_eq!(json["events"], serde_json::json!(3));
}

#[test]
fn status_do_indice_bate_com_o_contract() {
    let json = serde_json::to_value(IndexStatus::default()).expect("index_status serializa");
    exige_paridade("IndexStatus", &campos_da_interface("IndexStatus"), &json);
}

#[test]
fn relatorio_da_equipe_bate_com_team_report_do_contract() {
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
    exige_paridade("TeamReport", &campos_da_interface("TeamReport"), &json);
    exige_paridade(
        "AgentAnswer",
        &campos_da_interface("AgentAnswer"),
        &json["answers"][0],
    );

    assert_eq!(json["stop"], serde_json::json!("completed"));
    assert_eq!(json["answers"][0]["agent"], serde_json::json!("dev"));
    assert_eq!(json["roster"][1], serde_json::json!("revisor"));
}

/// A thread continua e' desenhada a partir de `transcript()`: pedido, ferramentas,
/// resposta, parada e o instante do turno (que a UI usa para os separadores de dia).
/// Se o Rust renomear qualquer um desses campos, o TS compila e a thread quebra.
#[test]
fn transcript_e_turnos_batem_com_o_contract() {
    let tr = Transcript {
        id: "1700000000000-1".into(),
        lines: 9,
        open: 0,
        turns: vec![Turn {
            n: 1,
            at_ms: 1_700_000_000_123,
            query: "leia Cargo.toml".into(),
            answer: "feito".into(),
            tools: vec![ToolStep {
                round: 1,
                name: "read_file".into(),
                target: Some("Cargo.toml".into()),
                chars: 120,
                blocked: false,
                action: false,
            }],
            stop: Some("completed".into()),
            rounds: 2,
            tokens: 900,
        }],
    };
    let json = serde_json::to_value(&tr).expect("transcript serializa");
    exige_paridade("Transcript", &campos_da_interface("Transcript"), &json);

    let turn = &json["turns"][0];
    exige_paridade("Turn", &campos_da_interface("Turn"), turn);
    exige_paridade("ToolStep", &campos_da_interface("ToolStep"), &turn["tools"][0]);

    // O separador de dia le `at_ms` como numero; `stop` nulo e' turno aberto.
    assert!(turn["at_ms"].is_number(), "at_ms tem de ser numero: {turn}");
    assert_eq!(turn["at_ms"], serde_json::json!(1_700_000_000_123u64));
    assert!(turn["stop"].is_string(), "stop fechado e' string: {turn}");
}

#[test]
fn seletor_de_sessoes_bate_com_session_info_do_contract() {
    let info = SessionInfo {
        id: "1700000000000-1".into(),
        turns: 3,
        bytes: 900,
        updated_ms: 1,
        last_query: "leia Cargo.toml".into(),
        last_stop: "completed".into(),
    };
    let json = serde_json::to_value(&info).expect("session info serializa");
    exige_paridade("SessionInfo", &campos_da_interface("SessionInfo"), &json);
    assert_eq!(json["turns"], serde_json::json!(3));
}

#[test]
fn seletor_de_papeis_bate_com_role_info_do_contract() {
    let role = RoleInfo {
        name: "dev".into(),
        role: "implementador".into(),
        instructions: "implementa e roda testes".into(),
    };
    let json = serde_json::to_value(&role).expect("role info serializa");
    exige_paridade("RoleInfo", &campos_da_interface("RoleInfo"), &json);
}

#[test]
fn doctor_e_checks_batem_com_o_contract() {
    let doc = rex_service::diagnose_with(&rex_core::RexConfig::default(), &|_| None);

    let json = serde_json::to_value(&doc).expect("doctor serializa");
    exige_paridade("Doctor", &campos_da_interface("Doctor"), &json);

    let item = json["checks"][0].clone();
    exige_paridade("Check", &campos_da_interface("Check"), &item);

    // O `level` serializado e o que o CSS pinta (`.badge--ok`, `.chip--warn`...).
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
/// O `contract.ts` declara a uniao `StopReason` com esses nomes.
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
    let mut do_rust = BTreeSet::new();
    for (stop, texto) in esperado {
        assert_eq!(
            serde_json::to_value(stop).expect("stop serializa"),
            serde_json::json!(texto)
        );
        do_rust.insert(texto.to_string());
    }

    // A uniao `StopReason` do TS tem de listar exatamente os mesmos nomes. A uniao
    // comeca em `export type StopReason =` e vai ate o primeiro `;`.
    let mut do_ts = BTreeSet::new();
    let mut dentro = false;
    for linha in linhas_ativas() {
        let t = linha.trim();
        if !dentro {
            if t.starts_with("export type StopReason") {
                dentro = true;
            }
            continue;
        }
        // Linhas do tipo: `  | "completed"` (uma variante) ou `  | "a" | "b";`.
        let fim = t.ends_with(';');
        for parte in t.split('|') {
            let parte = parte.trim().trim_end_matches(';').trim();
            let Some(abre) = parte.strip_prefix('"') else {
                continue;
            };
            let nome: String = abre.chars().take_while(|c| *c != '"').collect();
            if !nome.is_empty() {
                do_ts.insert(nome);
            }
        }
        if fim {
            break;
        }
    }
    assert!(
        !do_ts.is_empty(),
        "contract.ts declara StopReason mas o teste nao leu nenhuma variante"
    );
    assert_eq!(do_ts, do_rust, "StopReason do contract.ts divergiu do Rust");
}
