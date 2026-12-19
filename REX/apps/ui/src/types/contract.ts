/// Contrato Rust -> janela, escrito uma vez e usado em todo o front.
///
/// Cada tipo aqui espelha um `serde::Serialize` do Rust. Se um campo mudar de nome
/// la, o `npm run typecheck` acusa aqui — nao na tela do usuario.
/// Fonte de cada tipo:
///   - TurnEvent .......... crates/rex-agent/src/events.rs
///   - Metrics ........... crates/rex-agent/src/turn.rs
///   - Transcript/Turn/ToolStep ... crates/rex-session/src/lib.rs
///   - IndexStatus/SessionInfo/RoleInfo/TurnReport/TeamReport/AgentAnswer
///                         crates/rex-service/src/{service,team}.rs
///   - Doctor/Check/Level . crates/rex-service/src/doctor.rs

// --- chassi ---------------------------------------------------------------

/// Como o turno terminou (`StopReason::as_str`). Lista fechada: o `contract_ui`
/// cobra exatamente estes valores.
export type StopReason =
  | "completed"
  | "turn_ceiling"
  | "max_turns"
  | "stagnation"
  | "read_marathon"
  | "llm_error"
  | "cancelled";

export interface AppInfo {
  version: string;
  workspace: string;
  model: string;
  web_enabled: boolean;
  turn_ceiling: number | null;
}

export interface IndexStatus {
  root: string;
  files: number;
  source_files: number;
  symbols: number;
  refs: number;
  ast_files: number;
  reused: number;
  parsed: number;
}

// --- eventos do turno -----------------------------------------------------

/// Envelope de recurso da equipe: `agent` e quem emitiu, `inner` o evento real.
export type TurnEvent =
  | {
      kind: "anticipated";
      chars: number;
      files: number;
      web: number;
      actions: number;
      target: string | null;
    }
  | { kind: "round_started"; round: number }
  | { kind: "compacted"; dropped: number; anchors: number; structural: number }
  | { kind: "tool_called"; round: number; name: string; args_chars: number }
  | {
      kind: "tool_done";
      round: number;
      name: string;
      blocked: boolean;
      novelty: boolean;
      action: boolean;
      chars: number;
    }
  | { kind: "stopped"; reason: string }
  | {
      kind: "approval_requested";
      id: string;
      what: string;
      summary: string;
      detail: string;
    }
  | { kind: "team_round"; round: number; active: string[] }
  | {
      kind: "team_message";
      id: number;
      from: string;
      to: string[];
      msg_kind: string;
      chars: number;
    }
  | { kind: "team_agent"; agent: string; inner: TurnEvent };

export type TurnEventKind = TurnEvent["kind"];

// --- metricas -------------------------------------------------------------

export interface Metrics {
  rounds: number;
  model_calls: number;
  tool_calls: number;
  tool_blocked: number;
  channel_calls: number;
  compacted_results: number;
  compacted_anchors: number;
  compacted_structural: number;
  // ADR-045 (F8.3): argumentos volumosos trocados por marcador.
  compacted_args: number;
  compacted_args_chars: number;
  // ADR-047 (F8.4): resultados poupados por pin do arquivo em estudo.
  pinned_results: number;
  // ADR-048 (F8.5): chars liberados porque o teto `context_budget` estourou.
  budget_freed_chars: number;
  // ADR-053 (F8.10): pico de chars do prompt enviado ao modelo no turno.
  context_chars_peak: number;
  // ADR-049 (F8.6): arquivos materializados inteiros no prompt por estarem em estudo.
  studied_files: number;
  studied_chars: number;
  // ADR-051 (F8.8): chars do bloco de memoria do projeto (`.rex/memory.json`).
  memory_chars: number;
  prompt_tokens: number;
  completion_tokens: number;
  anticipated_chars: number;
  anticipated_files: number;
  anticipated_web: number;
  anticipated_actions: number;
  action_target: string | null;
  tool_cache_hits: number;
  anticipated_refs: number;
  index_parsed: number;
  index_reused: number;
  resumed_chars: number;
  reread_resolved: number;
  reread_extra_lines: number;
  // ADR-044 (F8.1): tokens de prompt servidos do cache do provedor.
  prompt_cache_hits: number;
}

// --- relatorios -----------------------------------------------------------

export interface TurnReport {
  answer: string;
  stop: StopReason;
  metrics: Metrics;
  events: number;
  session: string | null;
}

export interface AgentAnswer {
  agent: string;
  answer: string;
  stop: string;
}

export interface TeamReport {
  task: string;
  rounds: number;
  stop: string;
  transcript: string;
  answers: AgentAnswer[];
  roster: string[];
  turns: number;
  model_calls: number;
  tool_calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  session: string | null;
  events: number;
}

// --- sessoes --------------------------------------------------------------

export interface SessionInfo {
  id: string;
  turns: number;
  bytes: number;
  updated_ms: number;
  last_query: string;
  last_stop: string;
}

export interface ToolStep {
  round: number;
  name: string;
  target: string | null;
  chars: number;
  blocked: boolean;
  action: boolean;
}

/// Um turno inteiro. `stop: null` = turno **aberto** (a janela fechou no meio).
export interface Turn {
  n: number;
  /// Instante em que o turno comecou (ms desde a epoch). `0` em sessao antiga:
  /// a thread trata como "sem data" e agrupa no separador mais antigo.
  at_ms: number;
  query: string;
  answer: string;
  tools: ToolStep[];
  stop: string | null;
  rounds: number;
  tokens: number;
}

export interface Transcript {
  id: string;
  turns: Turn[];
  lines: number;
  open: number;
}

export interface RoleInfo {
  name: string;
  role: string;
  instructions: string;
}

// --- diagnostico ----------------------------------------------------------

export type Level = "ok" | "info" | "warn" | "fail";

export interface Check {
  group: string;
  name: string;
  value: string;
  level: Level;
  hint: string | null;
}

export interface Doctor {
  healthy: boolean;
  fails: number;
  warns: number;
  checks: Check[];
}

// --- estado do turno vivo (so do front) ----------------------------------

/// Passo de ferramenta "em voo": nasce de `tool_called` e fecha em `tool_done`.
export interface LiveTool {
  round: number;
  name: string;
  target: string | null;
  chars: number;
  blocked: boolean;
  action: boolean;
  pending?: boolean;
}

/// Turno ao vivo = `Turn` do Rust + o que so existe antes de gravar no disco.
export interface LiveTurn extends Omit<Turn, "stop"> {
  stop: string | null;
  live: true;
  key: string;
  events: NormalizedEvent[];
  metrics: Metrics | null;
  team?: boolean;
  roster?: string[];
}

/// Item da thread como o hook `useRex` guarda: o `Turn` persistido e o turno ao
/// vivo (`live: true`) sao o MESMO tipo — historico e stream desenham igual.
export interface ThreadTurn extends Turn {
  live?: boolean;
  key?: string;
  events?: NormalizedEvent[];
  metrics?: Metrics | null;
  team?: boolean;
  roster?: string[];
}

export interface ApprovalRequest {
  id: string;
  what: string;
  summary: string;
  detail: string;
}

// --- evento normalizado por `describeEvent` --------------------------------

export type Tone = "mute" | "ok" | "warn" | "fail" | "info" | "stop";

export interface EventPart {
  key: string;
  vars?: Record<string, string | number>;
}

/// O que a thread sabe desenhar: um evento do chassi ja traduzido para icone,
/// tom e chaves de i18n. `agent` presente = veio envelopado em `team_agent`.
export interface NormalizedEvent {
  kind: string;
  icon: string;
  tone: Tone;
  parts: EventPart[];
  extra: EventPart[];
  round?: number;
  tool?: string;
  step?: "called" | "done";
  blocked?: boolean;
  action?: boolean;
  novelty?: boolean;
  chars?: number;
  stop?: string;
  team?: boolean;
  agent?: string;
  nested?: boolean;
  approval?: ApprovalRequest;
  raw?: unknown;
}
