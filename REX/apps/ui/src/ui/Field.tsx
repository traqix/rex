import { useId } from "react";
import type {
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from "react";

import { Icon } from "./Icon";

/// Todo campo tem rotulo, dica e erro ligados por id (acessibilidade real, nao enfeite).
function useField(name?: string) {
  const auto = useId();
  const id = `f-${name || auto}`;
  return { id, hintId: `${id}-hint`, errId: `${id}-err` };
}

function Label({ htmlFor, children }: { htmlFor: string; children?: ReactNode }) {
  if (!children) return null;
  return (
    <label className="field__label" htmlFor={htmlFor}>
      {children}
    </label>
  );
}

interface FieldShell {
  label?: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  name?: string;
}

export interface InputProps extends FieldShell, InputHTMLAttributes<HTMLInputElement> {}

export function Input({ label, hint, error, name, icon: _icon, ...rest }: InputProps & { icon?: unknown }) {
  const { id, hintId, errId } = useField(name);
  return (
    <div className="field" data-invalid={error ? "true" : undefined}>
      <Label htmlFor={id}>{label}</Label>
      <input
        id={id}
        className="input"
        aria-describedby={
          [hint ? hintId : null, error ? errId : null].filter(Boolean).join(" ") || undefined
        }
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

export interface TextareaProps extends FieldShell, TextareaHTMLAttributes<HTMLTextAreaElement> {
  rows?: number;
}

export function Textarea({ label, hint, error, name, rows = 4, ...rest }: TextareaProps) {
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

export interface SelectProps extends FieldShell, SelectHTMLAttributes<HTMLSelectElement> {
  children?: ReactNode;
}

export function Select({ label, hint, error, name, children, ...rest }: SelectProps) {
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

export interface ToggleProps {
  label?: ReactNode;
  checked: boolean;
  onChange?: (checked: boolean) => void;
  disabled?: boolean;
  title?: string;
  id?: string;
}

export function Switch({ label, checked, onChange, disabled, title }: ToggleProps) {
  const id = useId();
  return (
    <label className="switch" htmlFor={id}>
      <input
        id={id}
        type="checkbox"
        role="switch"
        checked={checked}
        title={title}
        onChange={(e) => onChange?.(e.target.checked)}
        disabled={disabled}
      />
      <span className="switch__track" aria-hidden="true" />
      {label ? <span>{label}</span> : null}
    </label>
  );
}

export function Checkbox({ label, checked, onChange, disabled, title }: ToggleProps) {
  const id = useId();
  return (
    <label className="checkbox" htmlFor={id}>
      <input
        id={id}
        type="checkbox"
        checked={checked}
        title={title}
        onChange={(e) => onChange?.(e.target.checked)}
        disabled={disabled}
      />
      {label ? <span>{label}</span> : null}
    </label>
  );
}
