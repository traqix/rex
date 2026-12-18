// Normaliza o stream do chassi (`TurnEvent`) no que a thread desenha.
//
// Este arquivo e parte do CONTRATO com o Rust: `crates/rex-service/tests/contract_ui.rs`
// le o texto daqui e cobra duas coisas —
//   1. todo `ev.<campo>` citado existe no JSON que `TurnEvent` serializa;
//   2. o switch abaixo cobre EXATAMENTE as variantes de `TurnEvent` (e mais nenhuma).
//
// Por isso nenhum componente le `ev.*` direto: quem traduz evento em texto/icone
// e' este modulo, e o resto do app so ve o objeto normalizado.

import type {
  ApprovalRequest,
  EventPart,
  NormalizedEvent,
  Tone,
  TurnEvent,
  TurnEventKind,
} from "../types/contract";

/// O que `describeOne` devolve antes de receber o `kind`: o evento ja' traduzido.
type EventBody = Omit<NormalizedEvent, "kind">;

/// Um pedaco do texto do evento, sempre com chave de i18n.
function part(key: string, vars?: Record<string, string | number>): EventPart {
  return vars ? { key, vars } : { key };
}

/// Rotulo/tom/icone de cada variante, com as partes do texto ja separadas.
///
/// `parts` e' uma lista de pedacos traduziveis que a view junta com ` · `: assim
/// "antecipacao", "4021 chars" e "2 arquivos" viram chips independentes e cada
/// idioma escolhe a ordem sem quebrar a frase.
function describeOne(ev: TurnEvent): EventBody {
  switch (ev.kind) {
    case "anticipated":
      return {
        icon: "bolt",
        tone: "info" as Tone,
        parts: [
          part("app.event.anticipated"),
          part("app.event.chars", { count: ev.chars }),
          part("app.event.anticipatedFiles", { count: ev.files }),
        ],
        // `web` so aparece quando ha url antecipada: evento com 0 url e ruido.
        extra:
          ev.web || ev.actions || ev.target
            ? [
                ...(ev.web
                  ? [part("app.event.anticipatedWeb", { count: ev.web })]
                  : []),
                ...(ev.actions
                  ? [part("app.event.anticipatedActions", { count: ev.actions })]
                  : []),
                ...(ev.target
                  ? [part("app.event.anticipatedTarget", { target: ev.target })]
                  : []),
              ]
            : [],
      };

    case "round_started":
      return {
        icon: "refresh",
        tone: "mute" as Tone,
        parts: [part("app.event.roundStarted", { count: ev.round })],
        extra: [],
        round: ev.round,
      };

    case "compacted":
      return {
        icon: "layers",
        tone: "warn" as Tone,
        parts: [
          part("app.event.compacted"),
          part("app.event.dropped", { count: ev.dropped }),
        ],
        extra: [
          ...(ev.anchors ? [part("app.event.anchors", { count: ev.anchors })] : []),
          ...(ev.structural
            ? [part("app.event.structural", { count: ev.structural })]
            : []),
        ],
      };

    case "tool_called":
      return {
        icon: "terminal",
        tone: "mute" as Tone,
        parts: [part("app.event.toolCalled", { name: ev.name })],
        extra: [part("app.event.argsChars", { count: ev.args_chars })],
        round: ev.round,
        tool: ev.name,
        step: "called" as const,
      };

    case "tool_done":
      return {
        icon: ev.blocked ? "warn" : "check",
        tone: (ev.blocked ? "warn" : "mute") as Tone,
        parts: [part("app.event.toolDone", { name: ev.name })],
        extra: [
          ...(ev.blocked ? [part("app.event.blocked")] : []),
          ...(ev.action ? [part("app.event.action")] : []),
          ...(ev.novelty ? [part("app.event.novelty")] : []),
          part("app.event.chars", { count: ev.chars }),
        ],
        round: ev.round,
        tool: ev.name,
        step: "done" as const,
        blocked: ev.blocked,
        action: ev.action,
        novelty: ev.novelty,
        chars: ev.chars,
      };

    case "stopped":
      return {
        icon: "stop",
        tone: "stop" as Tone,
        parts: [part("app.event.stopped", { reason: ev.reason })],
        extra: [],
        stop: ev.reason,
      };

    case "approval_requested": {
      // O pedido em si vai inteiro para a barra de aprovacao (a thread so
      // mostra que ele existiu: quem decide e' o composer).
      const approval: ApprovalRequest = {
        id: ev.id,
        what: ev.what,
        summary: ev.summary,
        detail: ev.detail,
      };
      return {
        icon: "danger",
        tone: "warn" as Tone,
        parts: [part("app.event.approval", { summary: ev.summary })],
        extra: [],
        approval,
      };
    }

    case "team_round":
      return {
        icon: "agents",
        tone: "info" as Tone,
        parts: [
          part("app.event.teamRound", { count: ev.round }),
          part("app.event.teamActive", { names: (ev.active || []).join(", ") }),
        ],
        extra: [],
        round: ev.round,
        team: true,
      };

    case "team_message":
      return {
        icon: "chatDots",
        tone: "mute" as Tone,
        parts: [
          part("app.event.teamMessage", {
            id: ev.id,
            from: ev.from,
            to: (ev.to || []).join(", "),
          }),
          part("app.event.teamKind", { kind: ev.msg_kind }),
        ],
        extra: [part("app.event.chars", { count: ev.chars })],
        team: true,
      };

    case "team_agent":
      // O evento chega envelopado: `agent` diz de quem e' e `inner` e' o evento
      // de verdade. A normalizacao e' recursiva para a thread poder agrupar.
      return { ...describeOne(ev.inner), agent: ev.agent, nested: true };

    default: {
      // Variante desconhecida = Rust mais novo que o front: mostra o cru em vez
      // de sumir com o evento (o teste de contrato existe para isto nao passar).
      const raw = ev as { kind?: unknown };
      return {
        icon: "info",
        tone: "warn" as Tone,
        parts: [part("app.event.unknown", { kind: String(raw.kind) })],
        extra: [],
        raw: ev,
      };
    }
  }
}

/// Evento do chassi -> objeto que a thread sabe desenhar.
export function describeEvent(ev: TurnEvent): NormalizedEvent {
  return { ...describeOne(ev), kind: ev.kind };
}

/// Todos os `kind` que o front conhece (usado pelo teste e pelo roteador).
export const EVENT_KINDS: TurnEventKind[] = [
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
