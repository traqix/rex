import { useEffect, useRef } from "react";
import type { CSSProperties, HTMLAttributes, ReactNode } from "react";

import { Icon, type IconName } from "./Icon";
import { Button } from "./Button";

export type Tone = "neutral" | "accent" | "ok" | "warn" | "fail" | "info";

export function Badge({
  tone = "neutral",
  icon,
  children,
}: {
  tone?: Tone;
  icon?: IconName | (string & {});
  children?: ReactNode;
}) {
  const cls = ["badge", tone !== "neutral" ? `badge--${tone}` : ""].filter(Boolean).join(" ");
  return (
    <span className={cls}>
      {icon ? <Icon name={icon} size={12} /> : null}
      {children}
    </span>
  );
}

export function Chip({
  tone = "neutral",
  dot = false,
  icon,
  children,
  ...rest
}: { tone?: Tone; dot?: boolean; icon?: IconName | (string & {}); children?: ReactNode } &
  HTMLAttributes<HTMLSpanElement>) {
  const cls = ["chip", tone !== "neutral" ? `chip--${tone}` : ""].filter(Boolean).join(" ");
  return (
    <span className={cls} {...rest}>
      {dot ? <span className="chip__dot" /> : null}
      {icon ? <Icon name={icon} size={13} /> : null}
      {children}
    </span>
  );
}

export type BannerTone = "warn" | "fail" | "info" | "ok";

const BANNER_ICON: Record<BannerTone, IconName> = {
  warn: "warn",
  fail: "danger",
  info: "info",
  ok: "check",
};

export function Banner({
  tone = "warn",
  title,
  children,
  action,
}: {
  tone?: BannerTone;
  title?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className={`banner banner--${tone}`} role="status">
      <span className="banner__icon">
        <Icon name={BANNER_ICON[tone] || "info"} size={18} />
      </span>
      <div className="banner__body">
        {title ? <span className="banner__title">{title}</span> : null}
        {children ? <span className="banner__text">{children}</span> : null}
      </div>
      {action}
    </div>
  );
}

export function Empty({
  icon = "chatDots",
  title,
  text,
  action,
}: {
  icon?: IconName | (string & {});
  title?: ReactNode;
  text?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      <span className="empty__icon">
        <Icon name={icon} size={22} />
      </span>
      {title ? <span className="empty__title">{title}</span> : null}
      {text ? <span className="empty__text">{text}</span> : null}
      {action}
    </div>
  );
}

export function Skeleton({
  width = "100%",
  height = 12,
  radius,
  style,
}: {
  width?: number | string;
  height?: number | string;
  radius?: number | string;
  style?: CSSProperties;
}) {
  return (
    <span
      className="skeleton"
      style={{
        display: "block",
        width,
        height,
        borderRadius: radius,
        ...style,
      }}
    />
  );
}

export interface DialogProps {
  open: boolean;
  onClose?: () => void;
  title?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  labelledBy?: string;
}

/// Dialogo modal: fecha com Esc e no clique do fundo, devolve o foco ao abrir.
export function Dialog({ open, onClose, title, children, footer, labelledBy }: DialogProps) {
  const boxRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose?.();
    };
    document.addEventListener("keydown", onKey);
    boxRef.current?.focus();
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;
  return (
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose?.()}>
      <div
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
        tabIndex={-1}
        ref={boxRef}
      >
        <div className="dialog__head">
          <span className="dialog__title" id={labelledBy}>
            {title}
          </span>
          <Button variant="ghost" size="sm" iconOnly icon="close" aria-label="close" onClick={onClose} />
        </div>
        <div className="dialog__body">{children}</div>
        {footer ? <div className="dialog__foot">{footer}</div> : null}
      </div>
    </div>
  );
}
