// Normaliza o stream do chassi (`TurnEvent`) no que a thread desenha.
//
// Este arquivo e parte do CONTRATO com o Rust: `crates/rex-service/tests/contract_ui.rs`
// le o texto daqui e cobra duas coisas —
//   1. todo `ev.<campo>` citado existe no JSON que `TurnEvent` serializa;
//   2. o switch abaixo cobre EXATAMENTE as variantes de `TurnEvent` (e mais nenhuma).
//
// Por isso nenhum componente le `ev.*` direto: quem traduz evento em texto/icone
// e' este modulo, e o resto do app so ve o objeto normalizado.

/// Rotulo/tom/icone de cada variante, com as partes do texto ja separadas.
///
/// `parts` e' uma lista de pedacos traduziveis que a view junta com ` · `: assim
/// "antecipacao", "4021 chars" e "2 arquivos" viram chips independentes e cada
/// idioma escolhe a ordem sem quebrar a frase.
function describeOne(ev) {
  switch (ev.kind) {
    case "anticipated":
      return {
        icon: "bolt",
        tone: "info",
        parts: [
          { key: "app.event.anticipated" },
          { key: "app.event.chars", vars: { count: ev.chars } },
          { key: "app.event.anticipatedFiles", vars: { count: ev.files } },
        ],
        // `web` so aparece quando ha url antecipada: evento com 0 url e ruido.
        extra:
          ev.web || ev.actions || ev.target
            ? [
                ...(ev.web
                  ? [{ key: "app.event.anticipatedWeb", vars: { count: ev.web } }]
                  : []),
                ...(ev.actions
                  ? [{ key: "app.event.anticipatedActions", vars: { count: ev.actions } }]
                  : []),
                ...(ev.target
                  ? [{ key: "app.event.anticipatedTarget", vars: { target: ev.target } }]
                  : []),
              ]
            : [],
      };

    case "round_started":
      return {
        icon: "refresh",
        tone: "mute",
        parts: [{ key: "app.event.roundStarted", vars: { count: ev.round } }],
        extra: [],
        round: ev.round,
      };

    case "compacted":
      return {
        icon: "layers",
        tone: "warn",
        parts: [
          { key: "app.event.compacted" },
          { key: "app.event.dropped", vars: { count: ev.dropped } },
        ],
        extra: [
          ...(ev.anchors ? [{ key: "app.event.anchors", vars: { count: ev.anchors } }] : []),
          ...(ev.structural
            ? [{ key: "app.event.structural", vars: { count: ev.structural } }]
            : []),
        ],
      };

    case "tool_called":
      return {
        icon: "terminal",
        tone: "mute",
        parts: [{ key: "app.event.toolCalled", vars: { name: ev.name } }],
        extra: [{ key: "app.event.argsChars", vars: { count: ev.args_chars } }],
        round: ev.round,
        tool: ev.name,
        step: "called",
      };

    case "tool_done":
      return {
        icon: ev.blocked ? "warn" : "check",
        tone: ev.blocked ? "warn" : "mute",
        parts: [{ key: "app.event.toolDone", vars: { name: ev.name } }],
        extra: [
          ...(ev.blocked ? [{ key: "app.event.blocked" }] : []),
          ...(ev.action ? [{ key: "app.event.action" }] : []),
          ...(ev.novelty ? [{ key: "app.event.novelty" }] : []),
          { key: "app.event.chars", vars: { count: ev.chars } },
        ],
        round: ev.round,
        tool: ev.name,
        step: "done",
        blocked: ev.blocked,
        action: ev.action,
        novelty: ev.novelty,
        chars: ev.chars,
      };

    case "stopped":
      return {
        icon: "stop",
        tone: "stop",
        parts: [{ key: "app.event.stopped", vars: { reason: ev.reason } }],
        extra: [],
        stop: ev.reason,
      };

    case "approval_requested":
      return {
        icon: "danger",
        tone: "warn",
        parts: [{ key: "app.event.approval", vars: { summary: ev.summary } }],
        extra: [],
        // O pedido em si vai inteiro para a barra de aprovacao (a thread so
        // mostra que ele existiu: quem decide e' o composer).
        approval: {
          id: ev.id,
          what: ev.what,
          summary: ev.summary,
          detail: ev.detail,
        },
      };

    case "team_round":
      return {
        icon: "agents",
        tone: "info",
        parts: [
          { key: "app.event.teamRound", vars: { count: ev.round } },
          { key: "app.event.teamActive", vars: { names: (ev.active || []).join(", ") } },
        ],
        extra: [],
        round: ev.round,
        team: true,
      };

    case "team_message":
      return {
        icon: "chatDots",
        tone: "mute",
        parts: [
          {
            key: "app.event.teamMessage",
            vars: { id: ev.id, from: ev.from, to: (ev.to || []).join(", ") },
          },
          { key: "app.event.teamKind", vars: { kind: ev.msg_kind } },
        ],
        extra: [{ key: "app.event.chars", vars: { count: ev.chars } }],
        team: true,
      };

    case "team_agent":
      // O evento chega envelopado: `agent` diz de quem e' e `inner` e' o evento
      // de verdade. A normalizacao e' recursiva para a thread poder agrupar.
      return { ...describeOne(ev.inner), agent: ev.agent, nested: true };

    default:
      // Variante desconhecida = Rust mais novo que o front: mostra o cru em vez
      // de sumir com o evento (o teste de contrato existe para isto nao passar).
      return {
        icon: "info",
        tone: "warn",
        parts: [{ key: "app.event.unknown", vars: { kind: String(ev.kind) } }],
        extra: [],
        raw: ev,
      };
  }
}

/// Evento do chassi -> objeto que a thread sabe desenhar.
export function describeEvent(ev) {
  return { ...describeOne(ev), kind: ev.kind };
}

/// Todos os `kind` que o front conhece (usado pelo teste e pelo roteador).
export const EVENT_KINDS = [
  "anticipated",
  "round_started",
  "compacted",
  "tool_called",
  "tool_done",
  "stopped",
  "approval_requested",
  "team_round",
  "team_message",
  "team_agent",
];
