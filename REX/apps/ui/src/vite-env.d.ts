/// Tipos de ambiente do Vite (`import.meta.env`, assets e CSS).
///
/// Sem isto o TS nao conhece `import "./styles/x.css"` nem `import.json?v=4`.
/// `vite/client` e o unico pacote global que o front aceita: nada de `@types/node`
/// aqui — o codigo em `src/` roda no webview, nao no Node.
/// <reference types="vite/client" />
