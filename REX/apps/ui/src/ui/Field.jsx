import { useId } from "react";
import { Icon } from "./Icon.jsx";

/// Todo campo tem rotulo, dica e erro ligados por id (acessibilidade real, nao enfeite).
function useField(name) {
  const auto = useId();
  const id = `f-${name || auto}`;
  return { id, hintId: `${id}-hint`, errId: `${id}-err` };
}

function Label({ htmlFor, children }) {
  if (!children) return null;
  return (
    <label className="field__label" htmlFor={htmlFor}>
      {children}
    </label>
  );
}

export function Input({ label, hint, error, name, icon, ...rest }) {
  const { id, hintId, errId } = useField(name);
  return (
    <div className="field" data-invalid={error ? "true" : undefined}>
      <Label htmlFor={id}>{label}</Label>
      <input
        id={id}
        className="input"
        aria-describedby={[hint ? hintId : null, error ? errId : null].filter(Boolean).join(" ") || undefined}
        aria-invalid={error ? "true" : undefined}
        {...rest}
      />
      {hint && !error ? (
        <span className="field__hint" id={hintId}>
          {hint}
        </span>
      ) : null}
      {error ? (
        <span className="field__error" id={errId}>
          <Icon name="warn" size={13} />
          {error}
        </span>
      ) : null}
    </div>
  );
}

export function Textarea({ label, hint, error, name, rows = 4, ...rest }) {
  const { id, hintId, errId } = useField(name);
  return (
    <div className="field" data-invalid={error ? "true" : undefined}>
      <Label htmlFor={id}>{label}</Label>
      <textarea
        id={id}
        className="textarea"
        rows={rows}
        aria-describedby={hint ? hintId : error ? errId : undefined}
        {...rest}
      />
      {hint && !error ? (
        <span className="field__hint" id={hintId}>
          {hint}
        </span>
      ) : null}
      {error ? (
        <span className="field__error" id={errId}>
          <Icon name="warn" size={13} />
          {error}
        </span>
      ) : null}
    </div>
  );
}

export function Select({ label, hint, error, name, children, ...rest }) {
  const { id, hintId } = useField(name);
  return (
    <div className="field" data-invalid={error ? "true" : undefined}>
      <Label htmlFor={id}>{label}</Label>
      <select id={id} className="select" aria-describedby={hint ? hintId : undefined} {...rest}>
        {children}
      </select>
      {hint ? (
        <span className="field__hint" id={hintId}>
          {hint}
        </span>
      ) : null}
    </div>
  );
}

export function Switch({ label, checked, onChange, disabled, ...rest }) {
  const id = useId();
  return (
    <label className="switch" htmlFor={id}>
      <input
        id={id}
        type="checkbox"
        role="switch"
        checked={checked}
        onChange={(e) => onChange?.(e.target.checked)}
        disabled={disabled}
        {...rest}
      />
      <span className="switch__track" aria-hidden="true" />
      {label ? <span>{label}</span> : null}
    </label>
  );
}

export function Checkbox({ label, checked, onChange, disabled, ...rest }) {
  const id = useId();
  return (
    <label className="checkbox" htmlFor={id}>
      <input
        id={id}
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange?.(e.target.checked)}
        disabled={disabled}
        {...rest}
      />
      {label ? <span>{label}</span> : null}
    </label>
  );
}
