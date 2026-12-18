// Smoke test da pagina de design-system: renderiza em jsdom e cobra o que o
// build sozinho nao prova (secoes montadas, icones resolvidos, tema e idioma
// trocando de verdade). Roda com `npm run smoke`.
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import esbuild from "esbuild";
import { JSDOM } from "jsdom";

const falhas = [];
function check(nome, ok, extra = "") {
  if (ok) {
    console.log(`  ok   ${nome}`);
  } else {
    falhas.push(`${nome}${extra ? ` — ${extra}` : ""}`);
    console.log(`  FAIL ${nome}${extra ? ` — ${extra}` : ""}`);
  }
}

// --- DOM simulado ------------------------------------------------------------
const dom = new JSDOM("<!doctype html><html><body><div id=root></div></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
const { window } = dom;

// Recharts mede o container: sem estes dois o grafico nem monta no jsdom.
class RO {
  observe() {}
  unobserve() {}
  disconnect() {}
}
window.ResizeObserver = RO;
window.matchMedia =
  window.matchMedia ||
  (() => ({ matches: false, addEventListener() {}, removeEventListener() {} }));

for (const k of [
  "window",
  "document",
  "localStorage",
  "HTMLElement",
  "Element",
  "Node",
  "Event",
  "MouseEvent",
  "KeyboardEvent",
  "getComputedStyle",
  "requestAnimationFrame",
  "cancelAnimationFrame",
  "ResizeObserver",
  "matchMedia",
]) {
  // `navigator` e outros ja existem no Node como getter-only: defineProperty
  // sobrescreve sem cair no setter proibido.
  try {
    globalThis[k] = window[k];
  } catch {
    Object.defineProperty(globalThis, k, { value: window[k], configurable: true });
  }
}
globalThis.IS_REACT_ACT_ENVIRONMENT = false;

// --- bundle + import --------------------------------------------------------
const dir = mkdtempSync(join(tmpdir(), "rex-ui-smoke-"));
const out = join(dir, "entry.mjs");
await esbuild.build({
  entryPoints: [fileURLToPath(new URL("../src/smoke-entry.tsx", import.meta.url))],
  bundle: true,
  format: "esm",
  platform: "browser",
  jsx: "automatic",
  outfile: out,
  logLevel: "error",
  define: { "process.env.NODE_ENV": '"development"' },
});

const mod = await import(pathToFileURL(out).href);
const espera = (ms = 60) => new Promise((r) => setTimeout(r, ms));

mod.mount(window.document.getElementById("root"));
await espera(250);

const doc = window.document;
const texto = () => doc.body.textContent || "";

// --- 1. todas as secoes montam ---------------------------------------------
const ids = [...doc.querySelectorAll("section[id]")].map((s) => s.id);
const esperadas = [
  "foundations",
  "icons",
  "buttons",
  "forms",
  "data",
  "navigation",
  "overlays",
  "shell",
];
check(
  "todas as 8 secoes renderizam",
  esperadas.every((e) => ids.includes(e)),
  `achei: ${ids.join(", ")}`
);

// --- 2. todo icone do registro existe no pacote solar ------------------------
check(
  "registro de icones sem nomes quebrados",
  mod.MISSING.length === 0,
  mod.MISSING.join(", ")
);
check(
  "svgs de icone presentes no DOM",
  doc.querySelectorAll("svg.icon").length > 20,
  `${doc.querySelectorAll("svg.icon").length} svg`
);

// --- 3. i18n: default en-US e troca para pt-BR/es-ES ------------------------
check("default e en-US", doc.documentElement.lang === "en-US", doc.documentElement.lang);
check("texto em ingles", /Design System/i.test(texto()));

mod.setLocale("pt-BR");
await espera(150);
check("troca para pt-BR", doc.documentElement.lang === "pt-BR", doc.documentElement.lang);
check(
  "texto em portugues",
  /Fundamentos|Icones|Ícones|Botões/i.test(texto()),
  texto().slice(0, 120)
);

mod.setLocale("es-ES");
await espera(150);
check("troca para es-ES", doc.documentElement.lang === "es-ES", doc.documentElement.lang);
mod.setLocale("xx-XX");
await espera(80);
check("idioma invalido e ignorado", doc.documentElement.lang === "es-ES", doc.documentElement.lang);

// --- 4. tema: botao alterna data-theme --------------------------------------
const antes = doc.documentElement.dataset.theme;
const botaoTema = doc.querySelector("[data-theme-toggle]");
check("botao de tema existe", Boolean(botaoTema));
if (botaoTema) {
  botaoTema.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
  await espera(120);
  check(
    "tema alterna",
    doc.documentElement.dataset.theme !== antes,
    `${antes} -> ${doc.documentElement.dataset.theme}`
  );
}

// --- 5. previa do shell ------------------------------------------------------
const agentes = doc.querySelectorAll(".agent-item").length;
const chats = doc.querySelectorAll(".chat-item").length;
const mensagens = doc.querySelectorAll(".msg").length;
check(
  "previa do shell mostra agentes, chats e thread continua",
  agentes > 0 && chats > 0 && mensagens > 0,
  `${agentes} agentes, ${chats} chats, ${mensagens} mensagens`
);

// --- 6. markdown das respostas ----------------------------------------------
// Fence com `rust` (realce), negrito, link e um `script` que o DOMPurify tem de
// remover: o renderizador de resposta e' o que a thread usa em cada turno.
const hostMd = doc.createElement("div");
doc.body.appendChild(hostMd);
mod.mountMarkdown(
  hostMd,
  "## Plano\n\n- **ler** `Cargo.toml`\n\n```rust\nfn main() {}\n```\n\n<script>alert(1)</script>"
);
await espera(120);
check("markdown renderiza titulo e lista", !!hostMd.querySelector("h2") && !!hostMd.querySelector("li"));
check("markdown realca o bloco de codigo", !!hostMd.querySelector("pre code .hljs-keyword"), "sem span hljs");
check("markdown tem botao de copiar", !!hostMd.querySelector(".md-code__copy"));
check("markdown remove script injetado", !hostMd.querySelector("script"), "script sobreviveu");

// --- 7. busca dentro da thread (Ctrl+F) -------------------------------------
// A busca nao filtra: pinta. Duas passadas — texto puro (`splitMatch`, usado na
// bolha do pedido) e HTML ja sanitizado (`markHtml`, usado na resposta).
const checkBusca = mod.splitMatch("rode o doctor e rode de novo", "rode").filter((p) => p.hit);
check("splitMatch acha todas as ocorrencias", checkBusca.length === 2, `${checkBusca.length}`);

const hostFind = doc.createElement("div");
doc.body.appendChild(hostFind);
mod.mountMarkdown(hostFind, "rode o doctor\n\nrode de novo", "rode");
await espera(120);
const marcas = hostFind.querySelectorAll("mark.md-hit");
check("markdown realca as ocorrencias da busca", marcas.length === 2, `${marcas.length} marca(s)`);
check("realce preserva o texto original", /rode o doctor/.test(hostFind.textContent || ""));

// Busca curta (1 letra) nao pinta nada: nao ajuda e poluiria a tela.
const hostShort = doc.createElement("div");
doc.body.appendChild(hostShort);
mod.mountMarkdown(hostShort, "rode o doctor", "r");
await espera(120);
check("busca com 1 letra nao realca", hostShort.querySelectorAll("mark.md-hit").length === 0);

rmSync(dir, { recursive: true, force: true });

console.log("");
if (falhas.length) {
  console.log(`${falhas.length} falha(s):`);
  for (const f of falhas) console.log(` - ${f}`);
  process.exit(1);
}
console.log("smoke: tudo ok");
