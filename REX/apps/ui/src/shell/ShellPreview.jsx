import { useState } from "react";
import { useTranslation } from "react-i18next";

import { Icon } from "../ui/Icon.jsx";
import { Button } from "../ui/Button.jsx";
import { Input } from "../ui/Field.jsx";
import { Badge, Chip } from "../ui/Feedback.jsx";
import { Tabs } from "../ui/Surface.jsx";

/// PREVIA da anatomia do shell — nao e a janela real ainda.
///
/// O que ela prova: a sidebar guarda os AGENTES (quem executa) e os CHATS
/// (sessoes persistidas, cada uma um `.rex/sessions/<id>.jsonl`); a thread e
/// continua (todo o historico da sessao escolhida) e o composer so envia.
export function ShellPreview() {
  const { t } = useTranslation();
  const L = (k) => t(`ds.labels.${k}`);

  const [agent, setAgent] = useState("rex");
  const [chat, setChat] = useState("c2");
  const [term, setTerm] = useState("");
  const [view, setView] = useState("thread");
  const [draft, setDraft] = useState("");

  const agents = [
    { id: "rex", name: L("agentMain"), role: L("agentMainRole"), initials: "RX" },
    { id: "dev", name: L("agentDev"), role: L("agentDevRole"), initials: "DV" },
    { id: "revisor", name: L("agentReview"), role: L("agentReviewRole"), initials: "RV" },
  ];

  const chats = [
    { id: "c1", title: L("chatSample1"), meta: "completed · 2 · 12:04" },
    { id: "c2", title: L("chatSample2"), meta: "completed · 1 · 11:38" },
    { id: "c3", title: L("chatSample3"), meta: "turn_ceiling · 4 · 09:15" },
  ].filter((c) => c.title.toLowerCase().includes(term.toLowerCase()));

  const current = chats.find((c) => c.id === chat) || chats[0];

  return (
    <div
      className="app"
      style={{
        height: 560,
        border: "1px solid var(--line-strong)",
        borderRadius: "var(--radius-lg)",
        overflow: "hidden",
      }}
    >
      <aside className="sidebar">
        <div className="sidebar__brand">
          <Icon name="bolt" size={16} />
          REX
        </div>

        <div className="sidebar__scroll">
          <section className="sidebar__section">
            <div className="sidebar__section-head">
              <span className="sidebar__title">{L("agents")}</span>
              <Badge>{agents.length}</Badge>
            </div>
            {agents.map((a) => (
              <button
                key={a.id}
                type="button"
                className="agent-item"
                aria-current={agent === a.id}
                onClick={() => setAgent(a.id)}
              >
                <span className="agent-item__avatar">{a.initials}</span>
                <span className="agent-item__text">
                  <span className="agent-item__name">{a.name}</span>
                  <span className="agent-item__role">{a.role}</span>
                </span>
              </button>
            ))}
          </section>

          <section className="sidebar__section">
            <div className="sidebar__section-head">
              <span className="sidebar__title">{L("chats")}</span>
              <Button variant="ghost" size="sm" iconOnly icon="chatNew" aria-label={L("newChat")} />
            </div>
            <div className="sidebar__search">
              <Input
                name="chat-search"
                placeholder={L("searchChats")}
                value={term}
                onChange={(e) => setTerm(e.target.value)}
              />
            </div>
            {chats.map((c) => (
              <div
                key={c.id}
                className="chat-item"
                aria-current={current?.id === c.id}
              >
                <button
                  type="button"
                  className="chat-item__open"
                  onClick={() => setChat(c.id)}
                >
                  <span className="chat-item__title">{c.title}</span>
                  <span className="chat-item__meta">{c.meta}</span>
                </button>
                {/* As acoes ficam FORA do botao que abre o chat: botao dentro
                    de botao e HTML invalido e quebra leitor de tela. */}
                <span className="chat-item__actions">
                  <Button variant="ghost" size="sm" iconOnly icon="export" aria-label={L("export")} />
                  <Button variant="ghost" size="sm" iconOnly icon="trash" aria-label={L("delete")} />
                </span>
              </div>
            ))}
          </section>
        </div>

        <div className="sidebar__foot">
          <Button variant="ghost" size="sm" icon="settings" style={{ width: "100%" }}>
            {L("settings")}
          </Button>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <Icon name="chat" size={16} />
          <div style={{ minWidth: 0 }}>
            <div className="topbar__title">{current?.title}</div>
            <div className="topbar__sub">sessions/{current?.id} · {agent}</div>
          </div>
          <div className="topbar__spacer" />
          <Chip tone="ok" dot>
            {L("sampleStop")}
          </Chip>
        </header>

        <div className="thread">
          <div className="thread__inner">
            {view === "thread" ? (
              <>
                <div className="day-divider">today</div>
                <div className="msg msg--user">
                  <div className="msg__bubble">{L("sampleTurnUser")}</div>
                </div>
                <div className="msg msg--event">
                  <Icon name="terminal" size={13} />
                  {L("sampleTurnEvent")}
                </div>
                <div className="msg msg--event">
                  <Icon name="terminal" size={13} />
                  {L("sampleTurnEvent2")}
                </div>
                <div className="msg msg--agent">
                  <span className="msg__avatar">
                    <Icon name="bot" size={15} />
                  </span>
                  <div>
                    <div className="msg__bubble">{L("sampleTurnAnswer")}</div>
                    <div className="msg__meta">{L("sampleStop")}</div>
                  </div>
                </div>
              </>
            ) : (
              <div className="msg msg--event">
                <Icon name="graph" size={13} />
                {view === "metrics" ? "metrics view" : "doctor view"}
              </div>
            )}
          </div>
        </div>

        <footer className="composer">
          <div className="composer__inner">
            <div className="composer__box">
              <textarea
                className="composer__input"
                rows={1}
                placeholder={L("composerPlaceholder")}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
              />
              <Button
                variant="primary"
                iconOnly
                icon={draft ? "send" : "bolt"}
                aria-label={L("send")}
              />
            </div>
            <div className="composer__hint">
              <kbd>Ctrl</kbd>
              <kbd>Enter</kbd>
              <span>{L("send")}</span>
              <span style={{ marginLeft: "auto" }}>
                <Tabs
                  value={view}
                  onChange={setView}
                  tabs={[
                    { id: "thread", label: L("tabsThread"), icon: "chat" },
                    { id: "metrics", label: L("tabsMetrics"), icon: "chart" },
                    { id: "doctor", label: L("tabsDoctor"), icon: "cpu" },
                  ]}
                />
              </span>
            </div>
          </div>
        </footer>
      </div>
    </div>
  );
}
