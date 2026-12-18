import { Icon } from "./Icon.jsx";

export function Card({ title, aside, raised = false, children, className = "" }) {
  return (
    <section className={`card ${raised ? "card--raised" : ""} ${className}`.trim()}>
      {title || aside ? (
        <header className="card__head">
          {title ? <span className="card__title">{title}</span> : null}
          {aside}
        </header>
      ) : null}
      {children}
    </section>
  );
}

export function Stat({ label, value, tone = "neutral" }) {
  return (
    <div className={`stat ${tone !== "neutral" ? `stat--${tone}` : ""}`.trim()}>
      <span className="stat__value">{value}</span>
      <span className="stat__label">{label}</span>
    </div>
  );
}

export function KV({ k, v, tone }) {
  return (
    <div className="kv">
      <span className="kv__key">{k}</span>
      <span className={`kv__value ${tone === "ok" ? "kv__value--ok" : ""}`.trim()}>{v}</span>
    </div>
  );
}

export function Table({ columns, rows, getKey }) {
  return (
    <table className="table">
      <thead>
        <tr>
          {columns.map((c) => (
            <th key={c.key}>{c.label}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={getKey ? getKey(row) : i}>
            {columns.map((c) => (
              <td key={c.key} className={c.mono ? "table__mono" : undefined}>
                {c.render ? c.render(row) : row[c.key]}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function Tabs({ tabs, value, onChange }) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t) => (
        <button
          key={t.id}
          role="tab"
          className="tab"
          aria-selected={value === t.id}
          onClick={() => onChange(t.id)}
          type="button"
        >
          {t.icon ? <Icon name={t.icon} size={14} /> : null}
          {t.label}
        </button>
      ))}
    </div>
  );
}
