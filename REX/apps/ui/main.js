// Front sem build: usa o global do Tauri (withGlobalTauri: true).
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;

const $ = (id) => document.getElementById(id);
const log = $("log");

function line(text, cls) {
  const div = document.createElement("div");
  if (cls) div.className = cls;
  div.textContent = text;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

function describe(ev) {
  switch (ev.kind) {
    case "anticipated":
      return `antecipação: ${ev.chars} chars, ${ev.files} arquivo(s), ${ev.web} url(s)` +
        (ev.actions ? `, ${ev.actions} passo(s) de ação${ev.target ? ` → ${ev.target}` : ""}` : "");
    case "round_started":
      return `volta ${ev.round}`;
    case "compacted":
      return `compactação: ${ev.dropped} resultado(s) estigado(s)` +
        (ev.anchors ? `, ${ev.anchors} linha(s)-âncora preservada(s)` : "");
    case "tool_called":
      return `  → ${ev.name} (${ev.args_chars} chars de args)`;
    case "tool_done":
      return `  ← ${ev.name}${ev.blocked ? " [bloqueada]" : ""}${ev.novelty ? " [novidade]" : ""}`;
    case "stopped":
      return `parada: ${ev.reason}`;
    case "approval_requested":
      return `APROVAÇÃO PEDIDA: ${ev.summary}`;
    case "team_round":
      return `equipe · rodada ${ev.round}: ${(ev.active || []).join(", ")}`;
    case "team_message":
      return `  canal #${ev.id} ${ev.from} → ${(ev.to || []).join(", ")} [${ev.msg_kind}] (${ev.chars} chars)`;
    case "team_agent":
      return `[${ev.agent}] ${describe(ev.inner)}`;
    default:
      return JSON.stringify(ev);
  }
}

function showMetrics(m) {
  $("m-rounds").textContent = m.rounds;
  $("m-calls").textContent = m.model_calls;
  $("m-tools").textContent = m.tool_calls;
  $("m-blocked").textContent = m.tool_blocked;
  $("m-cache").textContent = m.tool_cache_hits;
  $("m-idx").textContent = `${m.index_reused}/${m.index_reused + m.index_parsed}`;
  $("m-ant").textContent = `${m.anticipated_chars} chars`;
  $("m-tokens").textContent = `${m.prompt_tokens}+${m.completion_tokens}`;
  $("m-comp").textContent = `${m.compacted_anchors} âncora(s)`;
}

function setRunning(running) {
  $("send").disabled = running;
  if ($("team")) $("team").disabled = running;
  $("stop").disabled = !running;
  $("query").disabled = running;
}

async function refreshHeader() {
  try {
    const info = await invoke("info");
    $("meta").textContent =
      `v${info.version} · ${info.workspace} · ${info.model}` +
      ` · web ${info.web_enabled ? "on" : "off"}` +
      ` · teto ${info.turn_ceiling ?? "sem teto"}`;
    const st = await invoke("index_status");
    $("st-files").textContent = st.files;
    $("st-src").textContent = st.source_files;
    $("st-sym").textContent = st.symbols;
    $("st-ast").textContent = `${st.ast_files}/${st.source_files}`;
    $("st-reuse").textContent = `${st.reused}/${st.reused + st.parsed}`;
  } catch (e) {
    $("meta").textContent = `erro: ${e}`;
  }
}

async function sendTeam() {
  const task = $("query").value.trim();
  if (!task) return;
  setRunning(true);
  log.textContent = "";
  line(`> [equipe] ${task}`, "answer");
  try {
    const team = await invoke("run_team", { task, maxRounds: 0 });
    line(team.transcript, "ev");
    for (const a of team.answers) line(`[${a.agent}] ${a.answer}`, "answer");
    line(
      `parada: ${team.stop} · ${team.rounds} rodada(s) · ${team.turns} turno(s) · ` +
        `${team.model_calls} chamada(s) de modelo · ${team.tool_calls} ferramenta(s) · ` +
        `sessao ${team.session ?? "-"} · ${team.events} eventos`,
      "stop"
    );
  } catch (e) {
    line(`equipe falhou: ${e}`, "stop");
  } finally {
    setRunning(false);
    $("query").value = "";
    $("query").focus();
  }
}

async function send() {
  const query = $("query").value.trim();
  if (!query) return;
  setRunning(true);
  log.textContent = "";
  line(`> ${query}`, "answer");
  try {
    const report = await invoke("run_turn", { query });
    showMetrics(report.metrics);
    line(report.answer, "answer");
    line(`parada: ${report.stop} · ${report.events} eventos · sessao ${report.session ?? "-"}`, "stop");
  } catch (e) {
    line(`falhou: ${e}`, "stop");
  } finally {
    setRunning(false);
    $("query").value = "";
    $("query").focus();
  }
}

function showApproval(ev) {
  $("ap-sum").textContent = ev.summary;
  $("ap-detail").textContent = ev.detail;
  $("approval").hidden = false;
  $("approval").dataset.id = ev.id;
}

async function respondApproval(allow) {
  const id = $("approval").dataset.id;
  $("approval").hidden = true;
  $("approval").dataset.id = "";
  try {
    await invoke("respond_approval", { id, allow });
  } catch (e) {
    line(`aprovação falhou: ${e}`, "stop");
  }
}

window.addEventListener("DOMContentLoaded", async () => {
  await listen("turn-event", (msg) => {
    const ev = msg.payload;
    line(describe(ev), "ev");
    if (ev.kind === "approval_requested") showApproval(ev);
  });
  $("ap-allow").addEventListener("click", () => respondApproval(true));
  $("ap-deny").addEventListener("click", () => respondApproval(false));
  $("send").addEventListener("click", send);
  if ($("team")) $("team").addEventListener("click", sendTeam);
  $("stop").addEventListener("click", () => invoke("cancel_turn"));
  $("query").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send();
  });
  await refreshHeader();
  $("query").focus();
});
