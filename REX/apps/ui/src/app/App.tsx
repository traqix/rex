import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useRex } from "./useRex";
import { useFlags } from "./flags";
import { chatTitle, clock, compact, initials, stopLabel, stopTone, withDayDividers } from "./format";
import { LOCALES, setLocale } from "../i18n/index";
import { Icon } from "../ui/Icon";
import { Button } from "../ui/Button";
import { Input } from "../ui/Field";
import { Badge, Banner, Chip, Dialog, Empty, Skeleton } from "../ui/Feedback";
import { Card, KV, Stat, Tabs } from "../ui/Surface";
import { Segmented } from "../ui/Segmented";
import { CanaryPanel } from "./CanaryPanel";
import { Markdown } from "../ui/Markdown";
import { MIN_QUERY, splitMatch } from "../ui/find";
import { TurnsArea, ToolsBar } from "./charts";
import { readDraft, writeDraft } from "./draft";
import type {
  Check,
  Doctor,
  NormalizedEvent,
  TeamReport,
  ThreadTurn,
} from "../types/contract";

/// A JANELA REAL.
///
/// Nada aqui inventa dados: tudo vem de `useRex` (Rust no Tauri, demo no
/// navegador). O que esta tela garante e' o contrato de leitura do chassi:
///
///   * sidebar = AGENTES (papéis de `roster`) + CHATS (sessoes `.jsonl`);
///   * thread = a sessao inteira, turno a turno, nunca "so a ultima mensagem";
///   * composer = pedido unico (`send`) ou equipe (`sendTeam`).
const SAMPLE = [
  "Explique a estrutura deste workspace.",
  "Onde esta o indice AST e como ele e montado?",
  "Rode o doctor e resuma o que esta falhando.",
];

export function App() {
  const { t } = useTranslation();
  const rex = useRex();
  // Camada de canario: cada recurso novo consulta a flag (ver `flags.ts`).
  const flags = useFlags();
  // Modo do composer: `solo` manda um pedido, `team` roda a equipe. E' por este
  // seletor que a pessoa sabe o que o botao de enviar vai fazer — antes havia um
  // botao "Equipe" avulso e a semantica do envio era adivinha.
  const [mode, setMode] = useState<"solo" | "team">("solo");
  const [tab, setTab] = useState("thread");
  const [term, setTerm] = useState("");
  const [draft, setDraft] = useState("");
  const [rounds, setRounds] = useState(0);
  const [doctorOpen, setDoctorOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [dark, setDark] = useState(readTheme);
  const threadRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const findRef = useRef<HTMLInputElement>(null);
  // `stickRef` = a pessoa esta' no fim da thread. So' assim o fim e' perseguido:
  // quem subiu para ler um turno antigo nao e' arrastado de volta pelo stream.
  const stickRef = useRef(true);
  const [find, setFind] = useState("");
  const [findOpen, setFindOpen] = useState(false);
  const [hit, setHit] = useState(0);
  const [hits, setHits] = useState(0);

  // Rascunho POR SESSAO: trocar de chat nao apaga o que estava sendo escrito.
  // O `ready` importa: antes do boot nao se sabe qual e' a sessao corrente.
  useEffect(() => {
    if (!rex.ready) return;
    setDraft(readDraft(rex.sessionId));
  }, [rex.ready, rex.sessionId]);

  // O campo cresce conforme o texto (ate o teto do CSS); sem isto o textarea
  // ficaria em uma linha e o texto longo sumiria por baixo do cursor.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 168)}px`;
  }, [draft]);

  // `data-theme` no <html> troca os tokens (tokens.css); a escolha e' lembrada.
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    try {
      localStorage.setItem("rex-theme", dark ? "dark" : "light");
    } catch {
      /* sem localStorage: vale so para esta sessao */
    }
  }, [dark]);

  // "Assinatura do fim" da thread: muda a cada token do turno vivo, mesmo que
  // `turns.length` nao mude. E' o que mantem a rolagem de quem esta' no fim.
  const tail = useMemo(() => {
    const last = rex.turns[rex.turns.length - 1];
    if (!last) return "";
    return `${last.answer.length}:${last.tools.length}:${last.events?.length ?? 0}`;
  }, [rex.turns]);

  // A thread segue o fim ENQUANTO a pessoa esta' no fim. Um turno chega em
  // streaming: se ela subiu para reler algo, o scroll nao briga com ela.
  useEffect(() => {
    const el = threadRef.current;
    if (!el) return;
    if (!stickRef.current) return;
    el.scrollTop = el.scrollHeight;
    // `tail` entra na lista: durante o streaming o turno vivo cresce sem que
    // `turns.length` mude, e sem isto a resposta nova apareceria fora da tela.
  }, [rex.turns.length, rex.running, tab, tail]);

  // Quem decide se "esta' no fim" e' a propria rolagem — com folga de 48px,
  // senao um pixel de arredondamento ja' desliga a perseguicao.
  const onThreadScroll = () => {
    const el = threadRef.current;
    if (!el) return;
    stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
  };

  // Ctrl+F / Cmd+F abre a busca da thread em vez da busca do navegador (que
  // acharia texto dentro do HTML mas nao levaria a ocorrencia a lugar nenhum).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
        e.preventDefault();
        setFindOpen(true);
        // O foco pede a proxima pintura: o input so' existe depois do render.
        requestAnimationFrame(() => findRef.current?.select());
      }
      if (e.key === "Escape" && findOpen) {
        setFindOpen(false);
        setFind("");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [findOpen]);

  // Conta as ocorrencias renderizadas (as que o `markMatches` pintou). Serve ao
  // "3 de 12" e tambem avisa quando nao ha nada — sem isso a busca e' um vazio.
  useEffect(() => {
    if (!findOpen) {
      setHits(0);
      setHit(0);
      return;
    }
    const el = threadRef.current;
    if (!el) return;
    const marks = el.querySelectorAll<HTMLElement>("mark.md-hit");
    setHits(marks.length);
    setHit((prev) => (marks.length ? Math.min(prev, marks.length - 1) : 0));
  }, [find, findOpen, rex.turns]);

  // Leva a ocorrencia ativa para a vista e a destaca das demais.
  const gotoHit = (index: number) => {
    const el = threadRef.current;
    if (!el) return;
    const marks = el.querySelectorAll<HTMLElement>("mark.md-hit");
    if (!marks.length) return;
    const next = ((index % marks.length) + marks.length) % marks.length;
    marks.forEach((m, i) => m.classList.toggle("md-hit--on", i === next));
    marks[next].scrollIntoView({ block: "center", behavior: "smooth" });
    setHit(next);
    stickRef.current = false;
  };

  const chats = useMemo(() => {
    const q = term.trim().toLowerCase();
    if (!q) return rex.sessions;
    return rex.sessions.filter((s) => {
      const hay = `${s.id} ${s.last_query}`.toLowerCase();
      return hay.includes(q);
    });
  }, [rex.sessions, term]);

  const current = rex.currentSession;
  const healthy = rex.doctor?.healthy;

  // O envio e' um so'; o MODO e' que decide o caminho. Assim a tecla de atalho
  // e o botao nunca divergem do que a pessoa escolheu.
  const team = mode === "team" && flags.values.composer_mode_switch;
  const submit = () => {
    const text = draft.trim();
    if (!text || rex.running) return;
    if (team) {
      if (rex.agents.length === 0) return;
      writeDraft(rex.sessionId, "");
      setDraft("");
      void rex.sendTeam(text, rounds);
      return;
    }
    writeDraft(rex.sessionId, "");
    setDraft("");
    void rex.send(text);
  };

  return (
    <div className="app" data-collapsed={collapsed ? "true" : undefined}>
      <aside className="sidebar">
        <div className="sidebar__brand">
          <Icon name="bolt" size={16} />
          {t("app.brand")}
          {rex.demo ? <Chip tone="info">{t("app.demo")}</Chip> : null}
        </div>

        <div className="sidebar__scroll">
          {/* --- agentes: quem executa (papeis do roster) -------------------- */}
          <section className="sidebar__section">
            <div className="sidebar__section-head">
              <span className="sidebar__title">{t("app.sidebar.agents")}</span>
              <Badge>{rex.roster.length}</Badge>
            </div>
            {rex.roster.length === 0 ? (
              <p className="sidebar__empty">{t("app.sidebar.agentsHint")}</p>
            ) : (
              rex.roster.map((r) => (
                <button
                  key={r.name}
                  type="button"
                  className="agent-item"
                  aria-pressed={rex.agents.includes(r.name)}
                  aria-current={rex.agents.includes(r.name)}
                  title={r.instructions || r.role}
                  onClick={() => rex.toggleAgent(r.name)}
                >
                  <span className="agent-item__avatar">{initials(r.name)}</span>
                  <span className="agent-item__text">
                    <span className="agent-item__name">{r.name}</span>
                    <span className="agent-item__role">{r.role}</span>
                  </span>
                  <Icon name={rex.agents.includes(r.name) ? "check" : "add"} size={14} />
                </button>
              ))
            )}
          </section>

          {/* --- chats: sessoes persistidas --------------------------------- */}
          <section className="sidebar__section">
            <div className="sidebar__section-head">
              <span className="sidebar__title">{t("app.sidebar.chats")}</span>
              <Button
                variant="ghost"
                size="sm"
                iconOnly
                icon="chatNew"
                aria-label={t("app.sidebar.newChat")}
                title={t("app.sidebar.newChat")}
                disabled={rex.running}
                onClick={() => void rex.newSession()}
              />
            </div>

            <div className="sidebar__search">
              <Input
                name="chat-search"
                placeholder={t("app.sidebar.searchChats")}
                value={term}
                onChange={(e) => setTerm(e.target.value)}
              />
            </div>

            {rex.sessions.length === 0 ? (
              <Empty icon="chatDots" title={t("app.sidebar.noChats")} text={t("app.sidebar.noChatsBody")} />
            ) : chats.length === 0 ? (
              <p className="sidebar__empty">{t("app.sidebar.noMatches")}</p>
            ) : (
              chats.map((s) => (
                <div key={s.id} className="chat-item" aria-current={s.id === rex.sessionId}>
                  <button
                    type="button"
                    className="chat-item__open"
                    disabled={rex.running}
                    title={chatTitle(s, t("app.sidebar.emptyTurn"))}
                    onClick={() => void rex.openSession(s.id)}
                  >
                    <span className="chat-item__bullet" aria-hidden="true">
                      {initials(chatTitle(s, t("app.sidebar.emptyTurn")))}
                    </span>
                    <span className="chat-item__title">
                      {chatTitle(s, t("app.sidebar.emptyTurn"))}
                    </span>
                    <span className="chat-item__meta">
                      {stopLabel(t, s.last_stop)} · {s.turns} · {clock(s.updated_ms)}
                    </span>
                  </button>
                  <span className="chat-item__actions">
                    <Chip tone={stopTone(s.last_stop)}>
                      {compact(s.bytes)}b
                    </Chip>
                  </span>
                </div>
              ))
            )}
          </section>
        </div>

        <div className="sidebar__foot">
          <Button
            variant="ghost"
            size="sm"
            icon="settings"
            style={{ width: "100%" }}
            onClick={() => setDoctorOpen(true)}
          >
            {t("app.sidebar.settings")}
          </Button>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <Button
            variant="ghost"
            size="sm"
            iconOnly
            icon="sidebar"
            aria-label={collapsed ? t("app.sidebar.expand") : t("app.sidebar.collapse")}
            title={collapsed ? t("app.sidebar.expand") : t("app.sidebar.collapse")}
            onClick={() => setCollapsed(!collapsed)}
          />
          <Icon name="chat" size={16} />
          <div style={{ minWidth: 0 }}>
            <div className="topbar__title">
              {current ? chatTitle(current, t("app.sidebar.emptyTurn")) : t("app.brand")}
            </div>
            <div className="topbar__sub">
              {t("app.topbar.session", { id: rex.sessionId || "-" })}
              {rex.info?.model ? ` · ${rex.info.model}` : ""}
            </div>
          </div>
          <div className="topbar__spacer" />

          {rex.running ? (
            <Chip tone="warn" dot>{t("app.topbar.running")}</Chip>
          ) : (
            <Chip dot>{t("app.topbar.idle")}</Chip>
          )}

          {rex.doctor ? (
            <Chip
              tone={healthy ? "ok" : rex.doctor.fails > 0 ? "fail" : "warn"}
              dot
              role="button"
              onClick={() => setDoctorOpen(true)}
            >
              {healthy
                ? t("app.topbar.healthOk")
                : rex.doctor.fails > 0
                  ? t("app.topbar.healthFail", { count: rex.doctor.fails })
                  : t("app.topbar.healthWarn", { count: rex.doctor.warns })}
            </Chip>
          ) : null}

          <select
            className="select"
            aria-label={t("app.topbar.language")}
            value={i18nLanguage()}
            onChange={(e) => setLocale(e.target.value)}
            style={{ width: "auto" }}
          >
            {LOCALES.map((l) => (
              <option key={l.code} value={l.code}>
                {l.label}
              </option>
            ))}
          </select>

          <Button
            variant="secondary"
            size="sm"
            iconOnly
            icon={dark ? "sun" : "moon"}
            aria-label={t("app.topbar.theme")}
            title={t("app.topbar.theme")}
            onClick={() => setDark(!dark)}
          />
          <Button
            variant="secondary"
            size="sm"
            icon="cpu"
            onClick={() => setDoctorOpen(true)}
          >
            {t("app.topbar.doctor")}
          </Button>
        </header>

        {flags.values.shell_tabs_viewbar ? (
          <nav className="viewbar" aria-label={t("app.views.label")}>
            <Tabs
              value={tab}
              onChange={setTab}
              tabs={[
                { id: "thread", label: t("app.views.thread"), icon: "chat" },
                { id: "metrics", label: t("app.views.metrics"), icon: "chart" },
                { id: "doctor", label: t("app.views.doctor"), icon: "cpu" },
              ]}
            />
            <span className="viewbar__spacer" />
            {current ? (
              <Chip tone={stopTone(current.last_stop)}>
                {stopLabel(t, current.last_stop)} · {t("app.topbar.turns", { count: current.turns })}
              </Chip>
            ) : null}
          </nav>
        ) : null}

        {rex.error ? (
          <div className="main__banner">
            <Banner
              tone="fail"
              title={t("app.error.title")}
              action={
                <Button variant="secondary" size="sm" onClick={rex.dismissError}>
                  {t("app.close")}
                </Button>
              }
            >
              {rex.error.startsWith("app.") ? t(rex.error) : rex.error}
            </Banner>
          </div>
        ) : null}

        {tab === "thread" ? (
          <div className="thread" ref={threadRef} onScroll={onThreadScroll}>
            {findOpen ? (
              <div className="findbar" role="search">
                <Icon name="search" size={14} />
                <input
                  ref={findRef}
                  className="findbar__input"
                  type="search"
                  aria-label={t("app.find.placeholder")}
                  placeholder={t("app.find.placeholder")}
                  value={find}
                  onChange={(e) => {
                    setFind(e.target.value);
                    setHit(0);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      gotoHit(e.shiftKey ? hit - 1 : hit + 1);
                    }
                  }}
                />
                <span className="findbar__count">
                  {find.trim().length >= MIN_QUERY
                    ? hits
                      ? t("app.find.count", { at: hit + 1, total: hits })
                      : t("app.find.none")
                    : null}
                </span>
                <Button
                  variant="ghost"
                  size="sm"
                  iconOnly
                  icon="chevronUp"
                  aria-label={t("app.find.prev")}
                  title={t("app.find.prev")}
                  disabled={!hits}
                  onClick={() => gotoHit(hit - 1)}
                />
                <Button
                  variant="ghost"
                  size="sm"
                  iconOnly
                  icon="chevronDown"
                  aria-label={t("app.find.next")}
                  title={t("app.find.next")}
                  disabled={!hits}
                  onClick={() => gotoHit(hit + 1)}
                />
                <Button
                  variant="ghost"
                  size="sm"
                  iconOnly
                  icon="close"
                  aria-label={t("app.find.close")}
                  title={t("app.find.close")}
                  onClick={() => {
                    setFindOpen(false);
                    setFind("");
                  }}
                />
              </div>
            ) : null}
            <div className="thread__inner">
              {!rex.ready ? (
                <>
                  <Skeleton width="35%" height={12} />
                  <Skeleton width="72%" height={14} />
                  <Skeleton width="58%" height={14} />
                </>
              ) : rex.turns.length === 0 ? (
                <Empty
                  icon="chatDots"
                  title={t("app.thread.emptyTitle")}
                  text={t("app.thread.emptyBody")}
                  action={
                    <div className="ds__row">
                      {SAMPLE.map((q) => (
                        <Button key={q} variant="secondary" size="sm" onClick={() => void rex.send(q)}>
                          {q}
                        </Button>
                      ))}
                    </div>
                  }
                />
              ) : (
                withDayDividers(rex.turns, t).map((row) =>
                  row.kind === "day" ? (
                    <div key={row.key} className="day-divider">
                      {row.label}
                    </div>
                  ) : (
                    <TurnView key={row.key} turn={row.turn} query={find.trim()} />
                  )
                )
              )}
              {rex.teamReport ? (
                <TeamView report={rex.teamReport} onClose={rex.clearTeamReport} query={find.trim()} />
              ) : null}
            </div>
          </div>
        ) : tab === "metrics" ? (
          <div className="thread">
            <div className="thread__inner">
              <MetricsView rex={rex} />
            </div>
          </div>
        ) : (
          <div className="thread">
            <div className="thread__inner">
              <DoctorView doctor={rex.doctor} loading={!rex.ready} />
            </div>
          </div>
        )}

        <footer className="composer">
          <div className="composer__inner">
            {rex.approval ? (
              <div className="approval">
                <div className="approval__summary">
                  <Icon name="danger" size={16} />
                  {t("app.approval.title")}
                </div>
                <p className="approval__detail">{rex.approval.summary}</p>
                {rex.approval.detail ? (
                  <pre className="approval__detail">{rex.approval.detail}</pre>
                ) : null}
                <div className="approval__row">
                  <Button variant="secondary" size="sm" onClick={() => void rex.answerApproval(false)}>
                    {t("app.approval.deny")}
                  </Button>
                  <Button variant="primary" size="sm" icon="check" onClick={() => void rex.answerApproval(true)}>
                    {t("app.approval.allow")}
                  </Button>
                </div>
              </div>
            ) : null}

            <div className="composer__box">
              <textarea
                ref={inputRef}
                className="composer__input"
                rows={1}
                placeholder={t("app.composer.placeholder")}
                value={draft}
                onChange={(e) => {
                  setDraft(e.target.value);
                  writeDraft(rex.sessionId, e.target.value);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                    e.preventDefault();
                    submit();
                  }
                }}
              />
              {rex.running ? (
                <Button
                  variant="secondary"
                  iconOnly
                  icon="stop"
                  aria-label={t("app.composer.stop")}
                  title={t("app.composer.stop")}
                  onClick={() => void rex.cancel()}
                />
              ) : (
                <Button
                  variant="primary"
                  iconOnly
                  icon="send"
                  aria-label={t("app.composer.send")}
                  title={t("app.composer.send")}
                  disabled={!draft.trim()}
                  onClick={submit}
                />
              )}
            </div>

            <div className="composer__bar">
              <kbd>Ctrl</kbd>
              <kbd>Enter</kbd>
              <span>{t("app.composer.send")}</span>

              <span className="composer__spacer" />

              {team ? (
                <label className="composer__rounds">
                  <span>{t("app.composer.rounds")}</span>
                  <input
                    className="input composer__rounds-input"
                    type="number"
                    min={0}
                    max={24}
                    value={rounds}
                    title={t("app.composer.roundsHint")}
                    onChange={(e) => setRounds(Math.max(0, Number(e.target.value) || 0))}
                  />
                </label>
              ) : null}

              {flags.values.composer_mode_switch ? (
                <Segmented
                  value={mode}
                  onChange={setMode}
                  ariaLabel={t("app.composer.mode")}
                  options={[
                    {
                      id: "solo",
                      label: t("app.composer.solo"),
                      icon: "bot",
                      title: t("app.composer.sendHint"),
                      disabled: rex.running,
                    },
                    {
                      id: "team",
                      label: t("app.composer.team"),
                      icon: "agents",
                      title: t("app.composer.teamHint"),
                      disabled: rex.running,
                    },
                  ]}
                />
              ) : null}

              {!flags.values.shell_tabs_viewbar ? (
                <span style={{ marginLeft: "auto" }}>
                  <Tabs
                    value={tab}
                    onChange={setTab}
                    tabs={[
                      { id: "thread", label: t("app.views.thread"), icon: "chat" },
                      { id: "metrics", label: t("app.views.metrics"), icon: "chart" },
                      { id: "doctor", label: t("app.views.doctor"), icon: "cpu" },
                    ]}
                  />
                </span>
              ) : null}
            </div>
          </div>
        </footer>
      </div>

      <Dialog
        open={doctorOpen}
        onClose={() => setDoctorOpen(false)}
        title={t("app.doctor.title")}
        labelledBy="doctor-dlg"
        footer={
          <>
            <Button variant="secondary" icon="refresh" onClick={() => void rex.refreshDoctor()}>
              {t("app.doctor.rerun")}
            </Button>
            <Button variant="primary" onClick={() => setDoctorOpen(false)}>
              {t("app.close")}
            </Button>
          </>
        }
      >
        <p className="ds__dim">{t("app.doctor.subtitle")}</p>
        <DoctorView doctor={rex.doctor} loading={!rex.ready} />
        <CanaryPanel />
      </Dialog>
    </div>
  );
}

/// Um turno da thread: pedido, ferramentas, resposta e parada.
///
/// Turno vivo (`live`) e turno persistido desenham igual — e' o que permite a
/// thread ser continua em vez de "apagar e reescrever" a cada envio.
function TurnView({ turn, query }: { turn: ThreadTurn; query?: string }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const events = turn.events || [];
  const tools = turn.tools || [];
  const rounds = turn.rounds || 0;

  return (
    <article className="turn" data-live={turn.live ? "true" : undefined}>
      <div className="msg msg--user">
        <div className="msg__bubble">
          {splitMatch(turn.query, query || "").map((part, i) =>
            part.hit ? (
              <mark key={i} className="md-hit">
                {part.text}
              </mark>
            ) : (
              <span key={i}>{part.text}</span>
            )
          )}
        </div>
      </div>

      {turn.live && tools.length === 0 && events.length === 0 ? (
        <div className="msg msg--event">
          <Icon name="clock" size={13} />
          {t("app.thread.work")}
        </div>
      ) : null}

      {tools.length > 0 ? (
        <div className="turn__tools">
          <button type="button" className="turn__tools-head" onClick={() => setOpen(!open)}>
            <Icon name={open ? "chevronDown" : "chevronRight"} size={13} />
            {t("app.thread.tools", { count: tools.length })}
            {rounds > 0 ? <span className="turn__sep" /> : null}
            {rounds > 0 ? t("app.thread.reasoning", { count: rounds }) : null}
          </button>
          {open ? (
            <ul className="turn__tool-list">
              {tools.map((tool, i) => (
                <li key={`${tool.name}-${i}`} className="turn__tool" data-blocked={tool.blocked ? "true" : undefined}>
                  <Icon name={tool.blocked ? "warn" : tool.action ? "bolt" : "terminal"} size={13} />
                  <code>{tool.name}</code>
                  <span className="turn__tool-target">{tool.target || ""}</span>
                  <span className="turn__tool-chars">
                    {t("app.event.chars", { count: tool.chars })}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {events.length > 0 ? (
        <div className="turn__events">
          {events.slice(-4).map((ev, i) => (
            <EventLine key={`${ev.kind}-${i}`} ev={ev} />
          ))}
        </div>
      ) : null}

      {turn.answer ? (
        <div className="msg msg--agent">
          <span className="msg__avatar">
            <Icon name="bot" size={15} />
          </span>
          <div>
            <div className="msg__bubble msg__bubble--md">
              <Markdown text={turn.answer} query={query} />
            </div>
            {turn.stop ? (
              <div className="msg__meta">
                {t("app.thread.turn", { n: turn.n || 0 })} · {stopLabel(t, turn.stop)} ·{" "}
                {compact(turn.tokens)} tokens
              </div>
            ) : null}
          </div>
        </div>
      ) : turn.stop ? (
        <div className="msg msg--event">
          <Icon name={turn.stop === "completed" ? "check" : "warn"} size={13} />
          {t("app.thread.noAnswer")} · {t("app.thread.stopped", { reason: stopLabel(t, turn.stop) })}
        </div>
      ) : null}

      {!turn.stop && !turn.live ? (
        <div className="msg msg--stopped">
          <Icon name="info" size={13} />
          {t("app.thread.openTurn")}
        </div>
      ) : null}

      {turn.stop && !turn.answer && turn.live ? (
        <div className="msg msg--stopped">
          <Icon name="info" size={13} />
          {t("app.thread.stopped", { reason: stopLabel(t, turn.stop) })}
        </div>
      ) : null}

      {turn.metrics ? (
        <div className="msg__meta">
          {t("app.thread.metrics", {
            rounds: turn.metrics.rounds,
            calls: turn.metrics.model_calls,
            tools: turn.metrics.tool_calls,
            tokens: compact(turn.metrics.prompt_tokens + turn.metrics.completion_tokens),
          })}
        </div>
      ) : null}
    </article>
  );
}

/// Linha de evento cru da linha do tempo (o que `describeEvent` normalizou).
function EventLine({ ev }: { ev: NormalizedEvent }) {
  const { t } = useTranslation();
  return (
    <div className="msg msg--event" data-tone={ev.tone}>
      <Icon name={ev.icon} size={13} />
      {ev.agent ? <strong>{ev.agent}</strong> : null}
      {ev.parts.map((p, i) => (
        <span key={`${p.key}-${i}`}>{t(p.key, p.vars as Record<string, unknown>)}</span>
      ))}
    </div>
  );
}

/// Respostas da equipe multi-agente (`run_team`): um cartao por papel.
///
/// O `TeamReport` ja vinha do Rust e era guardado no estado sem nunca ser
/// desenhado — a janela mostrava a thread mas perdia o resultado da equipe.
function TeamView({
  report,
  onClose,
  query,
}: {
  report: TeamReport;
  onClose: () => void;
  query?: string;
}) {
  const { t } = useTranslation();
  const answers = report.answers || [];

  return (
    <Card
      className="team"
      title={
        <span className="team__title">
          <Icon name="agents" size={14} />
          {t("app.team.title")}
        </span>
      }
      aside={
        <Button
          variant="ghost"
          size="sm"
          iconOnly
          icon="close"
          aria-label={t("app.close")}
          title={t("app.close")}
          onClick={onClose}
        />
      }
    >
      <p className="ds__dim">
        {t("app.team.summary", {
          rounds: report.rounds,
          turns: report.turns,
          calls: report.model_calls,
          tools: report.tool_calls,
          events: report.events,
        })}
      </p>

      {answers.length === 0 ? (
        <p className="ds__dim">{t("app.thread.noAnswer")}</p>
      ) : (
        <div className="team__list">
          {answers.map((a) => (
            <article key={a.agent} className="team__answer">
              <span className="team__avatar">{initials(a.agent)}</span>
              <div className="team__body">
                <div className="team__head">
                  <span className="team__agent">{a.agent}</span>
                  {a.stop ? (
                    <Chip tone={stopTone(a.stop)}>
                      {t("app.team.stop", { reason: stopLabel(t, a.stop) })}
                    </Chip>
                  ) : null}
                </div>
                <div className="team__text">
                  <Markdown text={a.answer} query={query} />
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </Card>
  );
}

/// Metricas do ultimo turno (recharts): tokens por turno e ferramentas.
function MetricsView({ rex }: { rex: ReturnType<typeof useRex> }) {
  const { t } = useTranslation();
  const m = rex.lastMetrics;
  const turns = rex.turns.filter((x) => x.tokens > 0);
  const tools = rex.turns.flatMap((x) => x.tools || []);

  const tokensData = turns.map((x) => ({
    turn: x.n,
    tokens: x.tokens,
  }));

  const toolCounts = new Map<string, number>();
  for (const tool of tools) toolCounts.set(tool.name, (toolCounts.get(tool.name) || 0) + 1);
  const toolsData = [...toolCounts.entries()].map(([tool, calls]) => ({ tool, calls }));

  return (
    <>
      <h2 className="ds__h2">{t("app.metrics.title")}</h2>
      {!m ? (
        <Empty icon="chart" title={t("app.metrics.title")} text={t("app.thread.emptyBody")} />
      ) : (
        <>
          <div className="ds__stats">
            <Stat label={t("app.metrics.rounds")} value={String(m.rounds)} />
            <Stat label={t("app.metrics.calls")} value={String(m.model_calls)} />
            <Stat label={t("app.metrics.tools")} value={String(m.tool_calls)} />
            <Stat label={t("app.metrics.blocked")} value={String(m.tool_blocked)} tone={m.tool_blocked ? "warn" : undefined} />
            <Stat label={t("app.metrics.cache")} value={String(m.tool_cache_hits)} tone="ok" />
          </div>
          <div className="ds__stats">
            <Stat label={t("app.metrics.index")} value={String(m.index_reused)} />
            <Stat label={t("app.metrics.anticipated")} value={compact(m.anticipated_chars)} />
            <Stat label={t("app.metrics.tokens")} value={`${compact(m.prompt_tokens)} / ${compact(m.completion_tokens)}`} />
            <Stat label={t("app.metrics.anchors")} value={String(m.compacted_anchors + m.compacted_structural)} />
            <Stat label={t("app.metrics.reread")} value={String(m.reread_extra_lines)} />
            <Stat label={t("app.metrics.pinned")} value={String(m.pinned_results)} />
            <Stat label={t("app.metrics.studied")} value={`${m.studied_files} / ${compact(m.studied_chars)}`} />
            <Stat label={t("app.metrics.memory")} value={compact(m.memory_chars)} />
            <Stat
              label={t("app.metrics.promptCache")}
              value={compact(m.prompt_cache_hits)}
              tone={m.prompt_cache_hits ? "ok" : undefined}
            />
            <Stat label={t("app.metrics.contextPeak")} value={compact(m.context_chars_peak)} />
          </div>

          <div className="ds__grid-2">
            <Card title={t("app.metrics.tokensChart")}>
              {tokensData.length ? (
                <TurnsArea data={tokensData} />
              ) : (
                <p className="ds__dim">{t("app.thread.emptyBody")}</p>
              )}
            </Card>
            <Card title={t("app.metrics.roundsChart")}>
              {toolsData.length ? (
                <ToolsBar data={toolsData} />
              ) : (
                <p className="ds__dim">{t("app.thread.emptyBody")}</p>
              )}
            </Card>
          </div>

          <Card title={t("app.metrics.title")}>
            <KV k={t("app.metrics.prompt")} v={compact(m.prompt_tokens)} />
            <KV k={t("app.metrics.completion")} v={compact(m.completion_tokens)} />
            <KV k={t("app.metrics.index")} v={`${m.index_reused} / ${m.index_parsed}`} tone="ok" />
            <KV k={t("app.metrics.anchors")} v={`${m.compacted_anchors} + ${m.compacted_structural}`} />
            <KV
              k={t("app.metrics.promptCache")}
              v={`${compact(m.prompt_cache_hits)} / ${compact(m.prompt_tokens)}`}
              tone="ok"
            />
          </Card>
        </>
      )}
    </>
  );
}

/// Diagnostico de ambiente: o mesmo relatorio do `rex doctor`.
function DoctorView({ doctor, loading }: { doctor: Doctor | null; loading: boolean }) {
  const { t } = useTranslation();
  if (loading) {
    return (
      <div className="ds__stack">
        <Skeleton width="40%" height={14} />
        <Skeleton width="80%" />
        <Skeleton width="65%" />
      </div>
    );
  }
  if (!doctor) {
    return <p className="ds__dim">{t("app.doctor.running")}</p>;
  }

  const groups = new Map<string, Check[]>();
  for (const check of doctor.checks) {
    const list = groups.get(check.group) || [];
    list.push(check);
    groups.set(check.group, list);
  }

  return (
    <>
      <div className="ds__row">
        <Chip tone={doctor.healthy ? "ok" : "fail"} dot>
          {doctor.healthy ? t("app.doctor.healthy") : t("app.doctor.unhealthy")}
        </Chip>
        <Chip tone={doctor.fails ? "fail" : undefined}>
          {t("app.doctor.fails", { count: doctor.fails })}
        </Chip>
        <Chip tone={doctor.warns ? "warn" : undefined}>
          {t("app.doctor.warns", { count: doctor.warns })}
        </Chip>
      </div>

      {[...groups.entries()].map(([group, checks]) => (
        <Card key={group} title={group}>
          {checks.map((check) => (
            <div key={`${check.group}-${check.name}`} className="doctor__row">
              <Badge
                tone={
                  check.level === "ok"
                    ? "ok"
                    : check.level === "fail"
                      ? "fail"
                      : check.level === "warn"
                        ? "warn"
                        : "info"
                }
              >
                {check.level}
              </Badge>
              <code className="doctor__name">{check.name}</code>
              <span className="doctor__value">{check.value}</span>
              {check.hint ? <span className="doctor__hint">{check.hint}</span> : null}
            </div>
          ))}
        </Card>
      ))}
    </>
  );
}

function readTheme(): boolean {
  try {
    return localStorage.getItem("rex-theme") !== "light";
  } catch {
    return true;
  }
}

function i18nLanguage(): string {
  try {
    return localStorage.getItem("rex-locale") || "en-US";
  } catch {
    return "en-US";
  }
}
