import { Icon } from "./Icon";
import type { IconName } from "./Icon";

export interface SegmentOption<T extends string> {
  id: T;
  label: string;
  icon?: IconName | (string & {});
  disabled?: boolean;
  title?: string;
}

/// Escolha EXCLUSIVA de modo (Solo / Equipe). Nao e' aba: aba troca a view;
/// segmented troca o significado do composer — por isso fica junto ao campo de
/// texto, com peso visual baixo (pilula afundada, sem contorno de destaque).
export function Segmented<T extends string>({
  value,
  options,
  onChange,
  ariaLabel,
}: {
  value: T;
  options: ReadonlyArray<SegmentOption<T>>;
  onChange: (id: T) => void;
  ariaLabel?: string;
}) {
  return (
    <div className="segmented" role="group" aria-label={ariaLabel}>
      {options.map((o) => {
        const active = o.id === value;
        return (
          <button
            key={o.id}
            type="button"
            className="segmented__option"
            aria-pressed={active}
            disabled={o.disabled}
            title={o.title || o.label}
            onClick={() => {
              if (!active) onChange(o.id);
            }}
          >
            {o.icon ? <Icon name={o.icon} size={13} /> : null}
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
