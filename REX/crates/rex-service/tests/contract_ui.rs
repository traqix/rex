//! Contrato entre o Rust e o front da janela (`apps/ui/main.js`).
//!
//! O front le campos por nome (`ev.kind`, `m.rounds`, `report.answer`, `st.files`...).
//! Se um `#[serde(rename)]` ou um nome de campo mudar, o JS quebra **sem** erro de
//! compilacao. Entao aqui o teste le o JS de verdade e exige que todo `prefixo.campo`
//! citado exista no JSON que o Rust produz - e que nao haja campo sobrando no switch.

use std::collections::BTreeSet;

use rex_agent::{Metrics, TurnEvent};
use rex_budget::meter::StopReason;
use rex_service::{IndexStatus, TurnReport};

/// O front como esta no disco (nao uma copia: se mudar, o teste ve).
const MAIN_JS: &str = include_str!("../../../apps/ui/main.js");

/// Linhas que nao sao comentario `//` (evita casar nomes citados em prosa).
fn linhas_ativas() -> impl Iterator<Item = &'static str> {
    MAIN_JS.lines().filter(|l| !l.trim_start().starts_with("//"))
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
        TurnEvent::Compacted { dropped: 2, anchors: 4 },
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
    let chaves: BTreeSet<&str> = json.as_object().unwrap().keys().map(|s| s.as_str()).collect();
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
    let chaves: BTreeSet<&str> = json.as_object().unwrap().keys().map(|s| s.as_str()).collect();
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
    let chaves: BTreeSet<&str> = json.as_object().unwrap().keys().map(|s| s.as_str()).collect();
    let usados = campos_do_front("st.");
    assert!(usados.len() >= 3, "leitura do JS parece vazia: {usados:?}");
    for campo in &usados {
        assert!(
            chaves.contains(campo.as_str()),
            "main.js le `st.{campo}` mas IndexStatus nao tem (tem: {chaves:?})"
        );
    }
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
