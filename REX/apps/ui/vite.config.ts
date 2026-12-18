import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/// Build do front: DUAS paginas na mesma origem.
///
///   * `index.html`    -> o app (a janela do Tauri carrega esta);
///   * `index.ds.html` -> a pagina de design-system (estudo e catalogo).
///
/// `base: "./"` e obrigatorio: no Tauri os assets sao servidos de `tauri://`
/// (relativos ao proprio documento), nao da raiz de um site.
///
/// O app legado (`legacy.html` + `main.js`, JS puro) fica FORA do build de
/// proposito: esta preservado para consulta, mas o contrato do front agora e o
/// `src/types/contract.ts` (ver `crates/rex-service/tests/contract_ui.rs`).
export default defineConfig({
  plugins: [react()],
  base: "./",
  build: {
    // `dist` e a pasta que o tauri.conf.json serve (`frontendDist`).
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      input: {
        app: "index.html",
        ds: "index.ds.html",
      },
    },
  },
  server: { port: 5173, strictPort: false },
});
