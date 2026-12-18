import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/// Build do front novo. Entrada = `index.ds.html` (pagina do design-system).
///
/// O app legado (`index.html` + `main.js`, em JS puro) fica FORA do build de
/// proposito: ele e cobrado por `crates/rex-service/tests/contract_ui.rs` e sera
/// substituido quando o shell React estiver pronto.
export default defineConfig({
  plugins: [react()],
  // `../ui` e a pasta que o tauri.conf.json serve: o build cai um nivel acima do src.
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      input: { ds: resolve(import.meta.dirname, "index.ds.html") },
    },
  },
  server: { port: 5173, strictPort: false },
});
