// Ponte com a casca Tauri: nenhuma regra de negocio aqui, so desenho.
// Todo campo lido neste arquivo (`ev.`, `m.`, `report.`, `team.`, `st.`, `sess.`,
// `role.`, `doc.`, `chk.`) e cobrado por `crates/rex-service/tests/contract_ui.rs`:
// mudar um nome no Rust sem mudar aqui quebra o teste, nao a janela.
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
        (ev.anchors ? `, ${ev.anchors} linha(s)-âncora preservada(s)` : "") +
        (ev.structural ? `, ${ev.structural} estrutura(s) do índice` : "");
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
  $("m-comp").textContent =
    `${m.compacted_anchors} âncora(s)` +
    (m.compacted_structural ? ` + ${m.compacted_structural} estrutura(s)` : "");
  // F7.20 (ADR-037): releitura de faixa ja compactada resolvida pelo indice.
  $("m-reread").textContent =
    `${m.reread_resolved} resolvida(s)` +
    (m.reread_extra_lines ? ` (+${m.reread_extra_lines} linha(s))` : "");
}

function setRunning(running) {
  $("send").disabled = running;
  if ($("team")) $("team").disabled = running;
  $("stop").disabled = !running;
  $("query").disabled = running;
  // Trocar de sessao ou de papeis no meio do trabalho confundiria o relatorio:
  // os seletores travam junto (ADR-030).
  for (const id of ["sess", "sess-new", "rounds"]) {
    const el = $(id);
    if (el) el.disabled = running;
  }
}

// --- tema (ADR-030) ---------------------------------------------------------
function applyTheme(dark) {
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  $("theme").textContent = dark ? "Tema claro" : "Tema escuro";
  try {
    localStorage.setItem("rex-theme", dark ? "dark" : "light");
  } catch (e) {
    /* sem localStorage: o tema vale so para esta sessao */
  }
}

function loadTheme() {
  let dark = true;
  try {
    dark = localStorage.getItem("rex-theme") !== "light";
  } catch (e) {
    dark = true;
  }
  applyTheme(dark);
}

// --- papeis da equipe -------------------------------------------------------
let rosterInfo = [];

function renderRoster(roles) {
  rosterInfo = roles || [];
  const wrap = $("roles");
  wrap.textContent = "";
  for (const role of rosterInfo) {
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = true;
    box.id = `role-${role.name}`;
    box.title = role.instructions;
    label.appendChild(box);
    label.appendChild(document.createTextNode(` ${role.name} · ${role.role}`));
    wrap.appendChild(label);
  }
}

function selectedRoster() {
  return rosterInfo
    .filter((r) => {
      const box = $(`role-${r.name}`);
      return !box || box.checked;
    })
    .map((r) => r.name);
}

// --- sessoes ---------------------------------------------------------------
async function refreshSessions() {
  const sel = $("sess");
  try {
    const list = await invoke("sessions");
    const current = await invoke("session_id");
    sel.textContent = "";
    for (const sess of list) {
      const opt = document.createElement("option");
      opt.value = sess.id;
      opt.textContent =
        `${sess.id} · ${sess.turns} turno(s) · ${sess.last_stop || "-"} · ${sess.last_query || "(sem pedido)"}`;
      sel.appendChild(opt);
    }
    if (current) {
      if (!list.some((sess) => sess.id === current)) {
        const opt = document.createElement("option");
        opt.value = current;
        opt.textContent = `${current} · nova`;
        sel.appendChild(opt);
      }
      sel.value = current;
    }
    // Historico desligado (`REX_SESSIONS=off`): sem lista e sem sessao corrente,
    // o seletor sai de cena em vez de aparecer vazio.
    $("sess").hidden = list.length === 0 && !current;
    $("sess-new").hidden = list.length === 0 && !current;
  } catch (e) {
    sel.hidden = true;
    $("sess-new").hidden = true;
  }
}

async function switchSession() {
  const id = $("sess").value;
  if (!id) return;
  try {
    await invoke("new_session", { id });
    line(`sessão: ${id}`, "ev");
  } catch (e) {
    line(`trocar de sessão falhou: ${e}`, "stop");
  }
}

async function newSession() {
  try {
    const id = await invoke("new_session", { id: null });
    line(`sessão nova: ${id ?? "-"}`, "ev");
    await refreshSessions();
  } catch (e) {
    line(`sessão nova falhou: ${e}`, "stop");
  }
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
  $("st-refs").textContent = st.refs;
    $("st-ast").textContent = `${st.ast_files}/${st.source_files}`;
    $("st-reuse").textContent = `${st.reused}/${st.reused + st.parsed}`;
  } catch (e) {
    $("meta").textContent = `erro: ${e}`;
  }
}

// --- diagnostico de ambiente (ADR-034/ADR-035) ------------------------------
// Mesmo relatorio do `rex doctor`: os campos lidos aqui (`doc.`, `chk.`) sao
// cobrados por `crates/rex-service/tests/contract_ui.rs`.
function openDoctor() {
  const dlg = $("doc-dlg");
  if (dlg && typeof dlg.showModal === "function") dlg.showModal();
}

function closeDoctor() {
  const dlg = $("doc-dlg");
  if (dlg && typeof dlg.close === "function") dlg.close();
}

function renderDoctor(doc) {
  const body = $("doc-body");
  body.textContent = "";
  const grupos = new Map();
  for (const chk of doc.checks || []) {
    const g = chk.group;
    if (!grupos.has(g)) grupos.set(g, []);
    grupos.get(g).push(chk);
  }
  for (const [grupo, itens] of grupos) {
    const h = document.createElement("h3");
    h.textContent = grupo;
    body.appendChild(h);
    for (const chk of itens) {
      const row = document.createElement("div");
      row.className = "row";
      const lv = document.createElement("span");
      lv.className = `lv ${chk.level}`;
      lv.textContent = chk.level;
      const val = document.createElement("span");
      val.textContent = `${chk.name}: ${chk.value}`;
      row.appendChild(lv);
      row.appendChild(val);
      body.appendChild(row);
      if (chk.hint) {
        const hint = document.createElement("div");
        hint.className = "hint";
        hint.textContent = `→ ${chk.hint}`;
        body.appendChild(hint);
      }
    }
  }
  $("doc-sum").textContent =
    `${doc.healthy ? "saudavel" : "com problema"} · ${doc.fails} falha(s) · ${doc.warns} aviso(s)`;
  openDoctor();
}

async function runDoctor() {
  try {
    renderDoctor(await invoke("doctor"));
  } catch (e) {
    line(`doctor falhou: ${e}`, "stop");
  }
}

// Chip do cabecalho: o veredito sem abrir o dialogo (custa um refresh do indice,
// entao so no boot e depois de cada turno).
async function refreshHealth() {
  const chip = $("health");
  if (!chip) return;
  try {
    const doc = await invoke("doctor");
    chip.hidden = false;
    chip.className = `chip ${doc.healthy ? (doc.warns ? "warn" : "ok") : "warn"}`;
    chip.textContent = doc.healthy
      ? (doc.warns ? `${doc.warns} aviso(s)` : "saudável")
      : `${doc.fails} falha(s)`;
    chip.title = "clique para ver o diagnóstico";
  } catch (e) {
    chip.hidden = true;
  }
}

// --- equipe -----------------------------------------------------------------
function showTeamAnswers(team) {
  const wrap = $("ans-list");
  wrap.textContent = "";
  for (const a of team.answers || []) {
    const row = document.createElement("div");
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = `[${a.agent}] parada: ${a.stop}`;
    const body = document.createElement("div");
    body.className = "body";
    body.textContent = a.answer;
    row.appendChild(who);
    row.appendChild(body);
    wrap.appendChild(row);
  }
  $("answers").hidden = !(team.answers && team.answers.length);
}

async function sendTeam() {
  const task = $("query").value.trim();
  if (!task) return;
  const roster = selectedRoster();
  if (roster.length === 0) {
    line("selecione ao menos um papel no painel", "stop");
    return;
  }
  setRunning(true);
  log.textContent = "";
  $("answers").hidden = true;
  line(`> [equipe: ${roster.join(", ")}] ${task}`, "answer");
  try {
    const rounds = parseInt($("rounds").value, 10) || 0;
    const team = await invoke("run_team", { task, maxRounds: rounds, roster });
    line(team.transcript, "ev");
    showTeamAnswers(team);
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
    refreshSessions();
  }
}

async function send() {
  const query = $("query").value.trim();
  if (!query) return;
  setRunning(true);
  log.textContent = "";
  $("answers").hidden = true;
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
    refreshSessions();
  }
}

// --- aprovacao (ADR-025) ----------------------------------------------------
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
  $("sess").addEventListener("change", switchSession);
  $("sess-new").addEventListener("click", newSession);
  if ($("doctor")) $("doctor").addEventListener("click", runDoctor);
  if ($("health")) $("health").addEventListener("click", runDoctor);
  if ($("doc-close")) $("doc-close").addEventListener("click", closeDoctor);
  $("theme").addEventListener("click", () => {
    applyTheme(document.documentElement.dataset.theme !== "dark");
  });
  $("query").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      send();
    }
  });
  loadTheme();
  try {
    renderRoster(await invoke("roster"));
  } catch (e) {
    renderRoster([]);
  }
  await refreshHeader();
  await refreshSessions();
  await refreshHealth();
  $("query").focus();
});
