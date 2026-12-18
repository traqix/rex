// Entrada usada so pelo smoke test (`scripts/smoke.mjs`): monta a pagina do
// design-system num DOM simulado. Nao importa CSS de proposito - o esbuild nao
// precisaria de loader e o teste olha comportamento, nao estilo.
import { createRoot } from "react-dom/client";
import type { Root } from "react-dom/client";

import { DesignSystem } from "./ds/DesignSystem";
import { I18nProvider, setLocale } from "./i18n/index";
import { ICON_NAMES, MISSING } from "./ui/Icon";
import { Markdown } from "./ui/Markdown";

/// Monta uma resposta markdown num container avulso (o smoke exercita o
/// renderizador sem precisar de uma thread inteira).
export function mountMarkdown(container: HTMLElement, text: string): Root {
  const root = createRoot(container);
  root.render(
    <I18nProvider>
      <Markdown text={text} />
    </I18nProvider>
  );
  return root;
}

export function mount(container: HTMLElement): Root {
  const root = createRoot(container);
  root.render(
    <I18nProvider>
      <DesignSystem />
    </I18nProvider>
  );
  return root;
}

export { setLocale, ICON_NAMES, MISSING };
