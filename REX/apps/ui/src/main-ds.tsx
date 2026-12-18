import React from "react";
import { createRoot } from "react-dom/client";

// Fontes self-host (sem CDN): o bundle carrega os woff2 do proprio app.
// A troca de familia e um token em styles/tokens.css (`--font-sans`/`--font-mono`).
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";

import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/components.css";
import "./styles/markdown.css";
import "./styles/find.css";
import "./styles/ds.css";

import { I18nProvider } from "./i18n/index";
import { DesignSystem } from "./ds/DesignSystem";

/// Entrada da PAGINA DE DESIGN-SYSTEM (`index.ds.html`).
///
/// Separada da entrada do app de proposito: `npm run dev` no navegador abre as
/// duas paginas, e o build multipagina gera `index.ds.html` ao lado do app.
const host = document.getElementById("root");
if (!host) {
  // Sem o no' raiz nao ha app: falha alto em vez de montar em lugar nenhum.
  throw new Error("REX: elemento #root nao encontrado no index.ds.html");
}

createRoot(host).render(
  <React.StrictMode>
    <I18nProvider>
      <DesignSystem />
    </I18nProvider>
  </React.StrictMode>
);
