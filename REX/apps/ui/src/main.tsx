import React from "react";
import { createRoot } from "react-dom/client";

// Fontes self-host (sem CDN): o bundle carrega os woff2 do proprio app.
// A troca de familia e um token em styles/tokens.css (`--font-sans`/`--font-mono`).
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";

import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/components.css";
import "./styles/shell.css";
import "./styles/markdown.css";
import "./styles/find.css";
import "./styles/ds.css";

import { I18nProvider } from "./i18n/index";
import { App } from "./app/App";

/// Entrada do APP (a janela do Tauri carrega `index.html`).
///
/// O `bridge` decide a fonte dos dados sozinho: no Tauri fala com o Rust por
/// `window.__TAURI__`; no navegador (`npm run dev`) cai na demo. Nada aqui
/// escolhe um caminho — quem navega ve a mesma tela nos dois casos.
const host = document.getElementById("root");
if (!host) {
  // Sem o no' raiz nao ha app: falha alto em vez de montar em lugar nenhum.
  throw new Error("REX: elemento #root nao encontrado no index.html");
}

createRoot(host).render(
  <React.StrictMode>
    <I18nProvider>
      <App />
    </I18nProvider>
  </React.StrictMode>
);
