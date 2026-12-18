import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { LOCALES, setLocale } from "../i18n/index";
import { ICON_NAMES, Icon, MISSING } from "../ui/Icon";
import { Button } from "../ui/Button";
import { Checkbox, Input, Select, Switch, Textarea } from "../ui/Field";
import { Badge, Banner, Chip, Dialog, Empty, Skeleton } from "../ui/Feedback";
import { Card, KV, Stat, Table, Tabs } from "../ui/Surface";
import { Segmented } from "../ui/Segmented";
import { ToolsBar, TurnsArea } from "./Chart";
import { ShellPreview } from "../shell/ShellPreview";

const SECTIONS = [
  "foundations",
  "icons",
  "buttons",
  "forms",
  "data",
  "navigation",
  "overlays",
  "shell",
];

const COLORS = [
  ["--bg", "surface-0"],
  ["--surface-1", "surface-1"],
  ["--surface-2", "surface-2"],
  ["--surface-3", "surface-3"],
  ["--surface-4", "surface-4"],
  ["--line", "line"],
  ["--line-strong", "line-strong"],
  ["--text", "text"],
  ["--text-dim", "text-dim"],
  ["--text-mute", "text-mute"],
  ["--accent", "accent"],
  ["--ok", "ok"],
  ["--warn", "warn"],
  ["--fail", "fail"],
  ["--info", "info"],
];

const SPACES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];
const RADII = ["xs", "sm", "md", "lg", "xl", "pill"];
const TYPE = [
  ["--text-3xl", "Display 32"],
  ["--text-2xl", "Title 25"],
  ["--text-xl", "Heading 20"],
  ["--text-lg", "Subheading 16"],
  ["--text-md", "Body 14"],
  ["--text-sm", "Small 12.5"],
  ["--text-xs", "Caption 11.5"],
  ["--text-2xs", "Overline 10.5"],
];

/// Texto de uma secao do design system (`ds.sections.<id>`), que no locale e' um
/// objeto `{ title, lead }` — nao uma string. `returnObjects` do i18next devolve
/// `unknown`, entao o formato e' declarado aqui e conferido por tipo.
interface SectionCopy {
  title: string;
  lead: string;
  colors?: string;
  typography?: string;
  spacing?: string;
  radii?: string;
  elevation?: string;
  focus?: string;
  chart?: string;
}

/// Linha da tabela de exemplo da secao `data`: o formato e' o mesmo que a coluna
/// `render` recebe (`Table<T>`), entao o tipo precisa existir para o `getKey`.
interface DemoRow {
  file: string;
  type: string;
  status: string;
  tone: "ok" | "accent" | "warn";
}

/// Linhas de exemplo da tabela: tipadas como `DemoRow[]` para o literal `"ok"`
/// nao alargar para `string` e o `render` continua sabendo o tom do `Badge`.
const DEMO_ROWS: DemoRow[] = [
  { file: "crates/rex-agent/src/events.rs", type: "rust", status: "ok", tone: "ok" },
  { file: "apps/ui/src/ui/Icon.tsx", type: "tsx", status: "new", tone: "accent" },
  { file: "crates/rex-session/src/lib.rs", type: "rust", status: "warn", tone: "warn" },
];

function useTheme(): readonly [boolean, (next: boolean) => void] {
  const [dark, setDark] = useState<boolean>(() => {
    try {
      return localStorage.getItem("rex-theme") !== "light";
    } catch (e) {
      return true;
    }
  });
  const apply = (next: boolean): void => {
    setDark(next);
    try {
      localStorage.setItem("rex-theme", next ? "dark" : "light");
    } catch (e) {
      /* sem localStorage: vale so para esta sessao */
    }
  };
  // `data-theme` no <html> e o que troca os tokens (tokens.css).
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }, [dark]);
  return [dark, apply] as const;
}

export function DesignSystem() {
  const { t, i18n } = useTranslation();
  const L = (k: string): string => t(`ds.labels.${k}`);
  const S = (k: string): SectionCopy =>
    t(`ds.sections.${k}`, { returnObjects: true }) as unknown as SectionCopy;
  const [dark, setDark] = useTheme();
  const [tab, setTab] = useState("thread");
  const [mode, setMode] = useState("solo");
  const [size, setSize] = useState("md");
  const [disabledSeg, setDisabledSeg] = useState("on");
  const [dialog, setDialog] = useState(false);
  const [sw, setSw] = useState(true);
  const [ck, setCk] = useState(true);

  return (
    <div className="ds">
      <aside className="ds__nav">
        <div className="sidebar__brand">
          <Icon name="palette" size={16} />
          {t("ds.title")}
        </div>
        <nav>
          {SECTIONS.map((id) => (
            <a key={id} href={`#${id}`} className="ds__link">
              <Icon name="chevronRight" size={13} />
              {t(`ds.nav.${id}`)}
            </a>
          ))}
        </nav>
        <div className="ds__nav-foot">
          <Chip icon="layers">{t("ds.version")}</Chip>
        </div>
      </aside>

      <main className="ds__main">
        <header className="ds__head">
          <div>
            <h1>{t("ds.title")}</h1>
            <p className="ds__lead">{t("ds.subtitle")}</p>
          </div>
          <div className="ds__controls">
            <Button
              variant="secondary"
              size="sm"
              icon={dark ? "moon" : "sun"}
              pressed={dark}
              data-theme-toggle=""
              onClick={() => setDark(!dark)}
              title={t("ds.theme.label")}
            >
              {dark ? t("ds.theme.dark") : t("ds.theme.light")}
            </Button>
            <Select
              name="locale"
              aria-label={t("ds.language")}
              value={i18n.language}
              onChange={(e) => setLocale(e.target.value)}
            >
              {LOCALES.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.label}
                </option>
              ))}
            </Select>
          </div>
        </header>

        {/* ---------------------------------------------------------------- */}
        <Section id="foundations" title={S("foundations").title} lead={S("foundations").lead}>
          <Card title={S("foundations").colors}>
            <div className="ds__swatches">
              {COLORS.map(([token, name]) => (
                <div key={token} className="ds__swatch">
                  <span className="ds__swatch-box" style={{ background: `var(${token})` }} />
                  <span className="ds__swatch-name">{name}</span>
                  <code>{token}</code>
                </div>
              ))}
            </div>
          </Card>

          <Card title={S("foundations").typography}>
            {TYPE.map(([token, label]) => (
              <div key={token} className="ds__type-row">
                <code>{token}</code>
                <span style={{ fontSize: `var(${token})`, letterSpacing: "var(--tracking-tight)" }}>
                  {label}
                </span>
              </div>
            ))}
          </Card>

          <div className="ds__grid-2">
            <Card title={S("foundations").spacing}>
              {SPACES.map((n) => (
                <div key={n} className="ds__space-row">
                  <code>--space-{n}</code>
                  <span className="ds__space-bar" style={{ width: `var(--space-${n})` }} />
                  <span className="ds__dim">{n === 10 ? "64px" : `${n * 4}px`}</span>
                </div>
              ))}
            </Card>

            <div className="ds__stack">
              <Card title={S("foundations").radii}>
                <div className="ds__radii">
                  {RADII.map((r) => (
                    <div key={r} className="ds__radius" style={{ borderRadius: `var(--radius-${r})` }}>
                      {r}
                    </div>
                  ))}
                </div>
              </Card>
              <Card title={S("foundations").elevation}>
                <div className="ds__elev">
                  {[1, 2, 3].map((n) => (
                    <div key={n} className="ds__elev-box" style={{ boxShadow: `var(--shadow-${n})` }}>
                      shadow-{n}
                    </div>
                  ))}
                </div>
              </Card>
              <Card title={S("foundations").focus}>
                <div className="ds__row">
                  <Button variant="secondary">Tab</Button>
                  <Input name="focus-demo" placeholder={L("query")} />
                </div>
              </Card>
            </div>
          </div>
        </Section>

        {/* ---------------------------------------------------------------- */}
        <Section id="icons" title={S("icons").title} lead={S("icons").lead}>
          <Banner tone={MISSING.length ? "fail" : "ok"} title={MISSING.length ? `${MISSING.length} missing` : "29 / 29"}>
            {MISSING.length ? MISSING.join(", ") : "@iconify-json/solar · solar:*:bold-duotone"}
          </Banner>
          <Card title={S("icons").title}>
            <div className="ds__icons">
              {Object.entries(ICON_NAMES).map(([key, id]) => (
                <div key={key} className="ds__icon" title={id}>
                  <Icon name={key} size={22} />
                  <code>{key}</code>
                </div>
              ))}
            </div>
          </Card>
        </Section>

        {/* ---------------------------------------------------------------- */}
        <Section id="buttons" title={S("buttons").title} lead={S("buttons").lead}>
          <Card title={L("primary") + " / " + L("secondary") + " / ghost"}>
            <div className="ds__row">
              <Button variant="primary">{L("primary")}</Button>
              <Button variant="secondary">{L("secondary")}</Button>
              <Button variant="ghost">{L("ghost")}</Button>
              <Button variant="subtle">{L("subtle")}</Button>
              <Button variant="danger">{L("danger")}</Button>
            </div>
            <div className="ds__row">
              <Button variant="primary" size="sm">{L("small")}</Button>
              <Button variant="primary">{L("medium")}</Button>
              <Button variant="primary" size="lg">{L("large")}</Button>
              <Button variant="secondary" loading>{L("loading")}</Button>
              <Button variant="secondary" disabled>{L("disabled")}</Button>
            </div>
            <div className="ds__row">
              <Button variant="primary" icon="send">{L("withIcon")}</Button>
              <Button variant="secondary" iconEnd="chevronDown">{L("withIcon")}</Button>
              <Button variant="ghost" iconOnly icon="copy" aria-label="copy" />
              <Button variant="ghost" iconOnly icon="refresh" aria-label="refresh" />
              <Button variant="secondary" pressed icon="stop">{L("toggled")}</Button>
            </div>
          </Card>
        </Section>

        {/* ---------------------------------------------------------------- */}
        <Section id="forms" title={S("forms").title} lead={S("forms").lead}>
          <div className="ds__grid-2">
            <Card>
              <div className="ds__stack">
                <Input name="name" label={L("name")} placeholder="Ada Lovelace" />
                <Input name="email" label={L("email")} hint={L("emailHint")} placeholder="ada@rex.dev" />
                <Input name="model" label={L("model")} error={L("errorMessage")} defaultValue="bad/model" />
                <Input name="field-disabled" label={L("disabledField")} disabled defaultValue="—" />
                <Select name="lang" label={L("language")} defaultValue="en-US">
                  {LOCALES.map((l) => (
                    <option key={l.code} value={l.code}>
                      {l.label}
                    </option>
                  ))}
                </Select>
              </div>
            </Card>
            <Card>
              <div className="ds__stack">
                <Textarea name="q" label={L("query")} placeholder={L("query")} rows={3} />
                <Switch label={L("switchOn")} checked={sw} onChange={setSw} />
                <Switch label={L("switchOff")} checked={!sw} onChange={(v) => setSw(!v)} />
                <Checkbox label={L("checkbox")} checked={ck} onChange={setCk} />
                <Checkbox label={L("disabledField")} checked={false} disabled />
              </div>
            </Card>
          </div>
        </Section>

        {/* ---------------------------------------------------------------- */}
        <Section id="data" title={S("data").title} lead={S("data").lead}>
          <div className="ds__stats">
            <Stat label={L("rounds")} value="3" />
            <Stat label={L("toolCalls")} value="7" />
            <Stat label={L("cacheHits")} value="4" tone="ok" />
            <Stat label={L("anchors")} value="12" tone="ok" />
            <Stat label={L("tokens")} value="1.4k" />
          </div>

          <div className="ds__grid-2">
            <Card title={S("data").chart + " · tokens/turno"}>
              <TurnsArea
                data={[
                  { turn: 1, tokens: 380 },
                  { turn: 2, tokens: 620 },
                  { turn: 3, tokens: 540 },
                  { turn: 4, tokens: 900 },
                  { turn: 5, tokens: 740 },
                ]}
              />
            </Card>
            <Card title={S("data").chart + " · ferramentas"}>
              <ToolsBar
                data={[
                  { tool: "read", calls: 9 },
                  { tool: "edit", calls: 4 },
                  { tool: "grep", calls: 6 },
                  { tool: "shell", calls: 2 },
                ]}
              />
            </Card>
          </div>

          <div className="ds__grid-2">
            <Card title={L("table")}>
              <Table
                columns={[
                  { key: "file", label: L("file"), mono: true },
                  { key: "type", label: L("type") },
                  {
                    key: "status",
                    label: L("status"),
                    render: (r: DemoRow) => <Badge tone={r.tone}>{r.status}</Badge>,
                  },
                ]}
                rows={DEMO_ROWS}
                getKey={(r) => r.file}
              />
            </Card>
            <Card title={L("keyValue")}>
              <KV k={L("rounds")} v="3" />
              <KV k={L("toolCalls")} v="7" />
              <KV k={L("cacheHits")} v="4 / 5" tone="ok" />
              <KV k={L("anchors")} v="12 + 3 structural" />
              <KV k={L("tokens")} v="900 + 500" />
            </Card>
          </div>
        </Section>

        {/* ---------------------------------------------------------------- */}
        <Section id="navigation" title={S("navigation").title} lead={S("navigation").lead}>
          <Card>
            <Tabs
              value={tab}
              onChange={setTab}
              tabs={[
                { id: "thread", label: L("tabsThread"), icon: "chat" },
                { id: "metrics", label: L("tabsMetrics"), icon: "chart" },
                { id: "doctor", label: L("tabsDoctor"), icon: "cpu" },
                { id: "team", label: L("tabsTeam"), icon: "agents" },
              ]}
            />
            <p className="ds__dim" style={{ marginTop: "var(--space-4)" }}>
              active tab: {tab}
            </p>
          </Card>
          <Card title={L("segmented")}>
            <div className="ds__row">
              <Segmented
                value={mode}
                onChange={setMode}
                ariaLabel={L("mode")}
                options={[
                  { id: "solo", label: L("solo"), icon: "bot" },
                  { id: "team", label: L("team"), icon: "agents" },
                ]}
              />
              <Segmented
                value={size}
                onChange={setSize}
                ariaLabel={L("size")}
                options={[
                  { id: "sm", label: L("small") },
                  { id: "md", label: L("medium") },
                  { id: "lg", label: L("large") },
                ]}
              />
              <Segmented
                value={disabledSeg}
                onChange={setDisabledSeg}
                ariaLabel={L("disabled")}
                options={[
                  { id: "on", label: L("toggled") },
                  { id: "off", label: L("disabled"), disabled: true },
                ]}
              />
            </div>
            <p className="ds__dim" style={{ marginTop: "var(--space-3)" }}>
              {mode} · {size} · {disabledSeg}
            </p>
          </Card>

          <Card title={L("badge") + " / " + L("chip")}>
            <div className="ds__row">
              <Badge>{L("neutral")}</Badge>
              <Badge tone="accent">{L("accent")}</Badge>
              <Badge tone="ok">{L("ok")}</Badge>
              <Badge tone="warn">{L("warn")}</Badge>
              <Badge tone="fail">{L("fail")}</Badge>
              <Badge tone="info">{L("info")}</Badge>
            </div>
            <div className="ds__row">
              <Chip dot>{L("neutral")}</Chip>
              <Chip tone="ok" dot>{L("ok")}</Chip>
              <Chip tone="warn" dot>{L("warn")}</Chip>
              <Chip tone="fail" dot>{L("fail")}</Chip>
              <Chip icon="clock">{L("tokens")}</Chip>
            </div>
          </Card>
        </Section>

        {/* ---------------------------------------------------------------- */}
        <Section id="overlays" title={S("overlays").title} lead={S("overlays").lead}>
          <Card>
            <div className="ds__stack">
              <Banner title={L("bannerTitle")} action={<Button size="sm" variant="secondary">{L("bannerAction")}</Button>}>
                {L("bannerBody")}
              </Banner>
              <Banner tone="fail" title={L("fail")}>{L("errorMessage")}</Banner>
              <Banner tone="info" title={L("info")}>{L("dialogBody")}</Banner>
            </div>
          </Card>

          <div className="ds__grid-2">
            <Card>
              <Empty
                icon="chatDots"
                title={L("emptyTitle")}
                text={L("emptyBody")}
                action={<Button variant="primary" icon="chatNew">{L("emptyAction")}</Button>}
              />
            </Card>
            <Card title={L("skeleton")}>
              <div className="ds__stack">
                <Skeleton width="62%" height={14} />
                <Skeleton width="100%" />
                <Skeleton width="84%" />
                <Skeleton width="40%" />
              </div>
            </Card>
          </div>

          <Card>
            <div className="ds__row">
              <Button variant="primary" icon="check" onClick={() => setDialog(true)}>
                {L("dialog")}
              </Button>
              <div className="approval" style={{ margin: 0, flex: 1 }}>
                <div className="approval__summary">
                  <Icon name="danger" size={16} />
                  {L("bannerTitle")}
                </div>
                <pre className="approval__detail">rm -rf build</pre>
                <div className="approval__row">
                  <Button variant="secondary" size="sm">{L("deny")}</Button>
                  <Button variant="primary" size="sm">{L("allow")}</Button>
                </div>
              </div>
            </div>
          </Card>
        </Section>

        {/* ---------------------------------------------------------------- */}
        <Section id="shell" title={S("shell").title} lead={S("shell").lead}>
          <ShellPreview />
        </Section>

        <Dialog
          open={dialog}
          onClose={() => setDialog(false)}
          title={L("dialogTitle")}
          labelledBy="dlg-title"
          footer={
            <>
              <Button variant="ghost" onClick={() => setDialog(false)}>{L("cancel")}</Button>
              <Button variant="danger" onClick={() => setDialog(false)}>{L("deny")}</Button>
              <Button variant="primary" icon="check" onClick={() => setDialog(false)}>{L("allow")}</Button>
            </>
          }
        >
          {L("dialogBody")}
        </Dialog>
      </main>
    </div>
  );
}

function Section({
  id,
  title,
  lead,
  children,
}: {
  id: string;
  title: string;
  lead: string;
  children?: ReactNode;
}) {
  return (
    <section id={id} className="ds__section">
      <header className="ds__section-head">
        <h2>{title}</h2>
        <p className="ds__lead">{lead}</p>
      </header>
      <div className="ds__section-body">{children}</div>
    </section>
  );
}
