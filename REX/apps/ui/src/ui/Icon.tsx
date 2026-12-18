import type { SVGProps } from "react";

import solar from "./solar-subset.json";

/// Unico conjunto de icones do produto: Solar (Bold Duotone).
///
/// O `body` do @iconify-json/solar usa `fill="currentColor"`, entao o glifo herda a
/// cor do texto — nada de SVG duplicado por tema. O JSON e embutido no bundle pelo
/// Vite, sem runtime do Iconify.
///
/// O arquivo lido aqui e um SUBSET (`solar-subset.json`), gerado por
/// `npm run icons` a partir dos nomes de `NAMES` abaixo — o icons.json do pacote
/// tem ~10.400 glifos e 13 MB. Rodar `npm run icons` depois de mexer em `NAMES`.
const NAMES = {
  // navegacao / shell
  chat: "chat-round-line-bold-duotone",
  chatNew: "add-circle-bold-duotone",
  chatDots: "chat-round-dots-bold-duotone",
  bot: "bot-bold-duotone",
  agents: "users-group-rounded-bold-duotone",
  sidebar: "sidebar-code-bold-duotone",
  search: "magnifer-bold-duotone",
  home: "home-bold-duotone",
  menu: "hamburger-menu-bold-duotone",
  dots: "menu-dots-bold-duotone",
  // acoes
  send: "plain-2-bold-duotone",
  play: "play-bold-duotone",
  pause: "pause-bold-duotone",
  stop: "stop-bold-duotone",
  plus: "add-bold-duotone",
  refresh: "refresh-bold-duotone",
  copy: "copy-bold-duotone",
  trash: "trash-bin-minimalistic-bold-duotone",
  download: "download-minimalistic-bold-duotone",
  export: "export-bold-duotone",
  settings: "settings-bold-duotone",
  tuning: "tuning-2-bold-duotone",
  close: "close-circle-bold-duotone",
  // estado
  check: "check-circle-bold-duotone",
  warn: "danger-triangle-bold-duotone",
  danger: "shield-warning-bold-duotone",
  info: "info-circle-bold-duotone",
  // tema / idioma
  moon: "moon-bold-duotone",
  sun: "sun-2-bold-duotone",
  globe: "globe-bold-duotone",
  language: "text-bold-duotone",
  // dados / chassi
  code: "code-bold-duotone",
  doc: "document-text-bold-duotone",
  folder: "folder-2-bold-duotone",
  layers: "layers-bold-duotone",
  cpu: "cpu-bold-duotone",
  graph: "graph-bold-duotone",
  chart: "chart-2-bold-duotone",
  pie: "pie-chart-bold-duotone",
  terminal: "command-bold-duotone",
  bolt: "lightning-bold-duotone",
  clock: "clock-circle-bold-duotone",
  history: "history-bold-duotone",
  palette: "palette-bold-duotone",
  widget: "widget-bold-duotone",
  add: "add-square-bold-duotone",
  tag: "tag-bold-duotone",
  keyboard: "keyboard-bold-duotone",
  cursor: "cursor-bold-duotone",
  eye: "eye-bold-duotone",
  // setas
  arrowRight: "arrow-right-bold-duotone",
  chevronDown: "alt-arrow-down-bold-duotone",
  chevronRight: "alt-arrow-right-bold-duotone",
  chevronUp: "alt-arrow-up-bold-duotone",
} as const;

/// Nomes semanticos que o codigo pode pedir. Nome fora daqui e erro de compilacao.
export type IconName = keyof typeof NAMES;

interface Glyph {
  body: string;
}

interface IconSet {
  width?: number;
  height?: number;
  icons: Record<string, Glyph>;
}

const SET = solar as unknown as IconSet;

/// Nomes pedidos pelo codigo que NAO existem no pacote (detectado em teste/dev).
export const MISSING: string[] = Object.entries(NAMES)
  .filter(([, id]) => !SET.icons[id])
  .map(([key, id]) => `${key}=${id}`);

export function iconIds(): string[] {
  return Object.values(NAMES);
}

export interface IconProps extends Omit<SVGProps<SVGSVGElement>, "name"> {
  /// Nome semantico de `NAMES` (ex.: `bolt`). Um id cru do Solar tambem passa.
  name: IconName | (string & {});
  size?: number;
  title?: string;
}

export function Icon({ name, size = 16, className = "", title, ...rest }: IconProps) {
  const id: string = (NAMES as Record<string, string>)[name] || name;
  const glyph = SET.icons[id];
  if (!glyph) {
    // Nao quebra a tela: desenha um quadrado tracejado para o defeito ficar visivel.
    return (
      <svg
        className={`icon ${className}`}
        width={size}
        height={size}
        viewBox="0 0 24 24"
        aria-hidden="true"
        {...rest}
      >
        <rect
          x="3"
          y="3"
          width="18"
          height="18"
          rx="3"
          fill="none"
          stroke="currentColor"
          strokeDasharray="3 3"
          opacity="0.6"
        />
      </svg>
    );
  }
  const vw = SET.width ?? 24;
  const vh = SET.height ?? 24;
  return (
    <svg
      className={`icon ${className}`}
      width={size}
      height={size}
      viewBox={`0 0 ${vw} ${vh}`}
      fill="none"
      aria-hidden={title ? undefined : true}
      role={title ? "img" : undefined}
      {...rest}
      dangerouslySetInnerHTML={{ __html: title ? `<title>${title}</title>${glyph.body}` : glyph.body }}
    />
  );
}

/// So para o teste de consistencia (scripts/check-icons.mjs tambem cobre).
export { NAMES as ICON_NAMES };
