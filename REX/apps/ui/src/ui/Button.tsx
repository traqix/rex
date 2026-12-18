import type { ButtonHTMLAttributes, ReactNode } from "react";

import { Icon, type IconName } from "./Icon";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "subtle" | "danger";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends Omit<ButtonHTMLAttributes<HTMLButtonElement>, "type"> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  icon?: IconName | (string & {});
  iconEnd?: IconName | (string & {});
  iconOnly?: boolean;
  loading?: boolean;
  pressed?: boolean;
  type?: "button" | "submit" | "reset";
  children?: ReactNode;
}

/// Botao unico do produto. `variant` controla a intencao, `size` a densidade.
export function Button({
  variant = "secondary",
  size = "md",
  icon,
  iconEnd,
  iconOnly = false,
  loading = false,
  pressed,
  children,
  className = "",
  type = "button",
  ...rest
}: ButtonProps) {
  const cls = [
    "btn",
    variant !== "secondary" ? `btn--${variant}` : "",
    size !== "md" ? `btn--${size}` : "",
    iconOnly ? "btn--icon" : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");
  const glyph = size === "sm" ? 14 : size === "lg" ? 17 : 15;
  return (
    <button
      type={type}
      className={cls}
      aria-pressed={pressed === undefined ? undefined : pressed}
      data-loading={loading ? "true" : undefined}
      {...rest}
    >
      {icon && !loading ? <Icon name={icon} size={iconOnly ? glyph + 1 : glyph} /> : null}
      {!iconOnly ? children : null}
      {iconEnd && !loading ? <Icon name={iconEnd} size={glyph} /> : null}
    </button>
  );
}
