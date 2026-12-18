import React from "react";
import { createRoot } from "react-dom/client";

// Fontes self-host (sem CDN): o bundle carrega os woff2 do proprio app.
// A troca de familia e um token em styles/tokens.css (`--font-sans`/`--font-mono`).
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";

import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/components.css";
import "./styles/ds.css";

import { I18nProvider } from "./i18n/index.jsx";
import { DesignSystem } from "./ds/DesignSystem.jsx";

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <I18nProvider>
      <DesignSystem />
    </I18nProvider>
  </React.StrictMode>
);
