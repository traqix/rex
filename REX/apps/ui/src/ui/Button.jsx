import { Icon } from "./Icon.jsx";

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
}) {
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
