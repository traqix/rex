// Ponte de demonstracao: responde como o Rust responderia, sem Rust.
//
// Serve a dois publicos:
//   * `npm run dev` no navegador (iterar a UI sem `cargo tauri dev`);
//   * `npm run smoke` (jsdom): o shell React e renderizado e exercitado com dados
//     reais no formato do contrato.
//
// Cada funcao aqui devolve EXATAMENTE o JSON que o comando de mesmo nome do Rust
// devolve (`SessionInfo`, `Transcript`, `Turn`, `ToolStep`, `TeamReport`...). Se o
// Rust mudar um campo, o `contract_ui.rs` acusa — a demo tem de copiar o formato.

import type { Bridge, TurnListener } from "./bridge";
import type {
  AppInfo,
  Doctor,
  IndexStatus,
  Metrics,
  RoleInfo,
  SessionInfo,
  Transcript,
  TurnEvent,
} from "../types/contract";

/// Passo de roteiro: um evento do chassi, ou a resposta final marcada por
/// `_answer` (que nao e' evento — o Rust nao emite isso, e' atalho da demo).
type DemoStep = (TurnEvent & { _answer?: never }) | { _answer: string };

const now = Date.now();

/// `SessionInfo` — o que `sessions()` devolve.
const SESSIONS: SessionInfo[] = [
  {
    id: "1755000000000-0421",
    turns: 3,
    bytes: 12840,
    updated_ms: now - 4 * 60 * 1000,
    last_query: "leia Cargo.toml e me diga o que o projeto faz",
    last_stop: "completed",
  },
  {
    id: "1754900000000-0421",
    turns: 1,
    bytes: 4120,
    updated_ms: now - 26 * 60 * 60 * 1000,
    last_query: "onde esta o indice AST e como ele e montado?",
    last_stop: "completed",
  },
  {
    id: "1754800000000-0421",
    turns: 2,
    bytes: 7310,
    updated_ms: now - 52 * 60 * 60 * 1000,
    last_query: "rode o doctor e me resuma o que esta falhando",
    last_stop: "turn_ceiling",
  },
];

/// `Transcript` — o que `session_transcript(id)` devolve. `turns` em ordem
/// cronologica; `stop: null` = turno aberto (a janela fechou no meio).
const TRANSCRIPTS: Record<string, Transcript> = {
  "1755000000000-0421": {
    id: "1755000000000-0421",
    lines: 42,
    open: 0,
    turns: [
      {
        n: 1,
        at_ms: now - 5 * 60 * 1000,
        query: "leia Cargo.toml e me diga o que o projeto faz",
        answer:
          "O workspace `rex` e' um chassi de harness em Rust.\n\n- `rex-core`: configuracao e tipos base\n- `rex-index`: indice do projeto por AST\n- `rex-agent`: loop do turno\n- `rex-service`: ponte com a janela\n\nO modelo so decide o proximo passo; leitura, indice e orcamento sao do chassi.",
        tools: [
          { round: 1, name: "read_file", target: "Cargo.toml", chars: 1820, blocked: false, action: false },
          { round: 1, name: "list_files", target: "crates", chars: 640, blocked: false, action: false },
          { round: 2, name: "search_text", target: "crates", chars: 980, blocked: false, action: false },
        ],
        stop: "completed",
        rounds: 2,
        tokens: 4180,
      },
      {
        n: 2,
        at_ms: now - 4 * 60 * 1000,
        query: "quais crates dependem de rex-core?",
        answer:
          "Praticamente todos: `rex-core` e' a base de configuracao. Dependem dele `rex-index`, `rex-agent`, `rex-tools`, `rex-service` e a CLI.\n\n`rex-session` so depende de `serde` — ele nao conhece configuracao, so o formato do `.jsonl`.",
        tools: [
          { round: 1, name: "graph", target: "rex-core", chars: 2120, blocked: false, action: false },
          { round: 1, name: "read_file", target: "crates/rex-session/src/lib.rs", chars: 4210, blocked: false, action: false },
          { round: 2, name: "run_command", target: "cargo tree", chars: 320, blocked: true, action: true },
        ],
        stop: "completed",
        rounds: 2,
        tokens: 5320,
      },
      {
        n: 3,
        at_ms: now - 3 * 60 * 1000,
        query: "e o formato do .jsonl das sessoes?",
        answer:
          "Cada linha e' um `Line` serializado:\n\n```json\n{\"kind\":\"turn\",\"n\":2}\n{\"kind\":\"user\",\"text\":\"...\"}\n{\"kind\":\"tool\",\"round\":1,\"name\":\"read_file\"}\n{\"kind\":\"answer\",\"text\":\"...\"}\n{\"kind\":\"stop\",\"reason\":\"completed\",\"rounds\":2,\"tokens\":5320}\n```\n\nLeitura tolerante: linha invalida e' descartada, o resto continua.",
        tools: [
          { round: 1, name: "read_file", target: "crates/rex-session/src/lib.rs", chars: 1810, blocked: false, action: false },
        ],
        stop: "completed",
        rounds: 1,
        tokens: 3340,
      },
    ],
  },
  "1754900000000-0421": {
    id: "1754900000000-0421",
    lines: 12,
    open: 0,
    turns: [
      {
        n: 1,
        at_ms: now - 27 * 60 * 60 * 1000,
        query: "onde esta o indice AST e como ele e montado?",
        answer:
          "O indice vive em `crates/rex-index`. `IndexHandle::refresh()` faz o delta (rele o que mudou, reaproveita o resto do cache) e o grafo de referencias e' montado por linguagem.",
        tools: [
          { round: 1, name: "search_text", target: "IndexHandle", chars: 720, blocked: false, action: false },
          { round: 1, name: "read_file", target: "crates/rex-index/src/lib.rs", chars: 5210, blocked: false, action: false },
        ],
        stop: "completed",
        rounds: 1,
        tokens: 2900,
      },
    ],
  },
  "1754800000000-0421": {
    id: "1754800000000-0421",
    lines: 22,
    open: 0,
    turns: [
      {
        n: 1,
        at_ms: now - 53 * 60 * 60 * 1000,
        query: "rode o doctor e me resuma o que esta falhando",
        answer:
          "O diagnostico tem 1 falha: `modelo.api_key` ausente (nenhuma das variaveis REX_API_KEY/OPENROUTER_API_KEY esta no ambiente).",
        tools: [{ round: 1, name: "run_command", target: "rex doctor", chars: 1120, blocked: false, action: true }],
        stop: "completed",
        rounds: 1,
        tokens: 2010,
      },
      {
        n: 2,
        at_ms: now - 52 * 60 * 60 * 1000,
        query: "e o indice, esta saudavel?",
        answer: "Sim: 42 arquivos-fonte, 318 simbolos, 118 referencias, AST completo.",
        tools: [{ round: 1, name: "list_files", target: "crates", chars: 420, blocked: false, action: false }],
        stop: "turn_ceiling",
        rounds: 4,
        tokens: 6100,
      },
    ],
  },
};

/// `RoleInfo` — o que `roster()` devolve.
const ROSTER: RoleInfo[] = [
  { name: "dev", role: "implementador", instructions: "implementa a mudanca e roda os testes" },
  { name: "revisor", role: "revisor", instructions: "le o diff e aponta risco e regressao" },
  { name: "pesquisador", role: "pesquisa", instructions: "levanta contexto no codigo antes de decidir" },
];

/// `Doctor` — o que `doctor()` devolve (mesmo relatorio do `rex doctor`).
const DOCTOR: Doctor = {
  healthy: false,
  fails: 1,
  warns: 2,
  checks: [
    { group: "ambiente", name: "versao", value: "rex 0.1.0 (windows x86_64)", level: "ok", hint: null },
    { group: "ambiente", name: "workspace", value: "C:\\dev\\rex", level: "ok", hint: null },
    {
      group: "modelo",
      name: "api_key",
      value: "ausente",
      level: "fail",
      hint: "defina REX_API_KEY (ou OPENROUTER_API_KEY) no ambiente ou no .env do projeto",
    },
    { group: "modelo", name: "modelo", value: "anthropic/claude-sonnet-4", level: "info", hint: null },
    {
      group: "indice",
      name: "arquivos",
      value: "42 arquivo(s), 38 fonte(s), 318 simbolo(s), 118 referencia(s)",
      level: "ok",
      hint: null,
    },
    { group: "indice", name: "delta", value: "0 relido(s), 42 reaproveitado(s), 0 removido(s)", level: "info", hint: null },
    { group: "indice", name: "ast.rust", value: "31/33", level: "warn", hint: "os arquivos restantes foram indexados pelo scanner lexico" },
    { group: "indice", name: "ast.javascript", value: "5/5", level: "ok", hint: null },
    { group: "chassi", name: "shell", value: "persistente", level: "info", hint: null },
    { group: "chassi", name: "aprovacao", value: "ask", level: "info", hint: null },
    { group: "sessoes", name: "gravadas", value: "3 em C:\\dev\\rex\\.rex\\sessions", level: "info", hint: null },
  ],
};

/// `IndexStatus` — o que `index_status()` devolve.
const INDEX_STATUS: IndexStatus = {
  root: "C:\\dev\\rex",
  files: 42,
  source_files: 38,
  symbols: 318,
  refs: 118,
  ast_files: 36,
  reused: 42,
  parsed: 0,
};

/// `AppInfo` — o que `info()` devolve.
const INFO: AppInfo = {
  version: "0.1.0",
  workspace: "C:\\dev\\rex",
  model: "anthropic/claude-sonnet-4",
  web_enabled: true,
  turn_ceiling: 24,
};

/// `Metrics` — o que `TurnReport.metrics` traz.
function metrics(n = 1): Metrics {
  return {
    rounds: n,
    model_calls: n,
    tool_calls: 2,
    tool_blocked: 0,
    channel_calls: 0,
    compacted_results: 2,
    compacted_anchors: 3,
    compacted_structural: 1,
    compacted_args: 1,
    compacted_args_chars: 30_000,
    pinned_results: 2,
    budget_freed_chars: 0,
  context_chars_peak: 18_400,
    prompt_tokens: 1200,
    completion_tokens: 640,
    prompt_cache_hits: 900,
    anticipated_chars: 4021,
    anticipated_files: 3,
    anticipated_web: 0,
    anticipated_actions: 0,
    action_target: null,
    tool_cache_hits: 1,
    anticipated_refs: 0,
    studied_files: 1,
    studied_chars: 2400,
    memory_chars: 860,
    index_parsed: 0,
    index_reused: 42,
    resumed_chars: 0,
    reread_resolved: 0,
    reread_extra_lines: 0,
  };
}

export function createDemoBridge(): Bridge {
  let current = "1755000000000-0421";
  let listeners: TurnListener[] = [];
  let running = false;
  let cancelled = false;
  let sequences: { answer?: string } = {};
  let turnCounter = 4;

  const emit = (ev: TurnEvent): void => {
    for (const cb of listeners) cb(ev);
  };

  /// Roteiro de eventos de um turno simples: antecipacao, voltas, ferramentas,
  /// parada. Espelha a ordem real que `rex-agent` emite.
  function scriptedTurn(query: string): DemoStep[] {
    return [
      { kind: "anticipated", chars: 4021, files: 3, web: 0, actions: 0, target: null },
      { kind: "round_started", round: 1 },
      { kind: "tool_called", round: 1, name: "read_file", args_chars: 48 },
      { kind: "tool_done", round: 1, name: "read_file", blocked: false, novelty: true, action: false, chars: 1820 },
      { kind: "tool_called", round: 1, name: "search_text", args_chars: 64 },
      { kind: "tool_done", round: 1, name: "search_text", blocked: false, novelty: true, action: false, chars: 980 },
      { kind: "round_started", round: 2 },
      { kind: "compacted", dropped: 2, anchors: 3, structural: 1 },
      { kind: "stopped", reason: "completed" },
      { _answer: `Resposta de demonstracao para: "${query}".\n\nO turno rodou 2 voltas, 2 ferramentas e parou em \`completed\`.` },
    ];
  }

  /// A demo "roda" o turno em passos de 12ms para a thread se animar de verdade.
  function play(steps: DemoStep[], onFinish: () => void): void {
    let i = 0;
    const next = () => {
      if (cancelled) {
        emit({ kind: "stopped", reason: "cancelled" });
        cancelled = false;
        running = false;
        onFinish();
        return;
      }
      if (i >= steps.length) {
        running = false;
        onFinish();
        return;
      }
      const step = steps[i++];
      if ("_answer" in step) {
        sequences.answer = step._answer;
      } else {
        emit(step);
      }
      setTimeout(next, 12);
    };
    next();
  }

  return {
    demo: true,

    info: async () => INFO,
    indexStatus: async () => INDEX_STATUS,
    doctor: async () => DOCTOR,
    sessions: async () => SESSIONS.slice(),
    sessionId: async () => current,
    transcript: async (id) => {
      const key = id ?? current;
      return (
        TRANSCRIPTS[key] ?? { id: key, turns: [], lines: 0, open: 0 }
      );
    },
    newSession: async (id) => {
      if (id) {
        current = id;
        return id;
      }
      const created = `${now}-${String(turnCounter++).padStart(4, "0")}`;
      TRANSCRIPTS[created] = { id: created, turns: [], lines: 0, open: 0 };
      SESSIONS.unshift({
        id: created,
        turns: 0,
        bytes: 0,
        updated_ms: Date.now(),
        last_query: "",
        last_stop: "",
      });
      current = created;
      return created;
    },
    roster: async () => ROSTER.slice(),
    cancelTurn: async () => {
      cancelled = running;
      return true;
    },
    respondApproval: async (id) => {
      emit({ kind: "tool_done", round: 1, name: "run_command", blocked: !id, novelty: false, action: true, chars: 12 });
      return true;
    },

    runTurn: async (query) => {
      running = true;
      cancelled = false;
      await new Promise<void>((resolve) => {
        play(scriptedTurn(query), () => resolve());
      });
      return {
        answer: sequences.answer || "",
        stop: cancelled ? "cancelled" : "completed",
        metrics: metrics(2),
        events: 9,
        session: current,
      };
    },

    runTeam: async (task) => {
      running = true;
      cancelled = false;
      await new Promise<void>((resolve) => {
        play(
          [
            { kind: "team_round", round: 1, active: ["dev", "revisor"] },
            { kind: "team_agent", agent: "dev", inner: { kind: "round_started", round: 1 } },
            { kind: "team_agent", agent: "dev", inner: { kind: "tool_called", round: 1, name: "write_file", args_chars: 210 } },
            { kind: "team_agent", agent: "dev", inner: { kind: "tool_done", round: 1, name: "write_file", blocked: false, novelty: true, action: true, chars: 120 } },
            { kind: "team_message", id: 1, from: "dev", to: ["revisor"], msg_kind: "handoff", chars: 180 },
            { kind: "team_agent", agent: "revisor", inner: { kind: "stopped", reason: "completed" } },
            { kind: "stopped", reason: "completed" },
          ],
          () => resolve()
        );
      });
      return {
        task,
        rounds: 1,
        stop: "completed",
        transcript: "(demo: canal da equipe)",
        answers: [
          { agent: "dev", answer: `Implementei a mudanca pedida: ${task}`, stop: "completed" },
          { agent: "revisor", answer: "Sem regressao aparente; um teste de borda a mais seria bom.", stop: "completed" },
        ],
        roster: ["dev", "revisor"],
        turns: 2,
        model_calls: 3,
        tool_calls: 1,
        prompt_tokens: 2400,
        completion_tokens: 900,
        session: current,
        events: 7,
      };
    },

    onEvent: (cb) => {
      listeners.push(cb);
      return () => {
        listeners = listeners.filter((l) => l !== cb);
      };
    },
  };
}
