// Realce de sintaxe: `highlight.js/lib/core` + so' as linguagens que importam.
//
// O entrypoint `highlight.js/lib/common` carrega ~40 grammars (quase 200 kB
// sozinho). O REX so' responde codigo de um punhado de linguagens — Rust, TS/JS,
// JSON, shell, TOML/INI, YAML, SQL, Python, diff, marcação. Registrando uma a
// uma o bundle cai e o realce continua o mesmo para o que aparece de verdade.
//
// O que nao estiver aqui (nem como alias) cai no escape puro do `Markdown.tsx`:
// o bloco continua legivel, so' nao ganha cor. Acrescentar uma linguagem e'
// uma linha abaixo — nada mais precisa mudar.

import hljs from "highlight.js/lib/core";

import bash from "highlight.js/lib/languages/bash";
import css from "highlight.js/lib/languages/css";
import diff from "highlight.js/lib/languages/diff";
import dos from "highlight.js/lib/languages/dos";
import ini from "highlight.js/lib/languages/ini";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import plaintext from "highlight.js/lib/languages/plaintext";
import powershell from "highlight.js/lib/languages/powershell";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import shell from "highlight.js/lib/languages/shell";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";

/// Nome canonico -> gramatica. A ordem nao importa; o registro e' por chave.
const LANGUAGES: ReadonlyArray<readonly [string, unknown]> = [
  ["bash", bash],
  ["css", css],
  ["diff", diff],
  ["dos", dos],
  ["ini", ini],
  ["javascript", javascript],
  ["json", json],
  ["markdown", markdown],
  ["plaintext", plaintext],
  ["powershell", powershell],
  ["python", python],
  ["rust", rust],
  ["shell", shell],
  ["sql", sql],
  ["typescript", typescript],
  ["xml", xml],
  ["yaml", yaml],
];

/// Apelidos que as fences do modelo usam e que o highlight.js nao conhece:
/// sem eles ```` ```ts ````, ```` ```sh ```` ou ```` ```toml ```` ficariam sem cor.
///
/// `toml` nao tem gramatica propria no highlight.js; `ini` (`[secao]` +
/// `chave = valor` + comentario `#`) e' o mesmo formato na pratica.
const ALIASES: ReadonlyArray<readonly [string[], string]> = [
  [["ts", "tsx"], "typescript"],
  [["js", "jsx", "mjs", "cjs"], "javascript"],
  [["sh", "zsh", "console"], "bash"],
  [["ps1", "pwsh"], "powershell"],
  [["bat", "cmd"], "dos"],
  [["html", "xhtml", "svg", "vue"], "xml"],
  [["md"], "markdown"],
  [["yml"], "yaml"],
  [["toml", "cfg", "conf", "properties"], "ini"],
];

let registered = false;

/// Registra as gramaticas uma unica vez (o modulo pode ser reavaliado em HMR).
export function registerLanguages(): void {
  if (registered) return;
  for (const [name, grammar] of LANGUAGES) {
    hljs.registerLanguage(name, grammar as Parameters<typeof hljs.registerLanguage>[1]);
  }
  for (const [alias, name] of ALIASES) {
    hljs.registerAliases(alias, { languageName: name });
  }
  registered = true;
}

registerLanguages();

/// Lista dos nomes que tem realce. Serve ao teste de fumaça: prova que o
/// subset esta' ligado sem abrir o pacote inteiro.
export const REGISTERED: ReadonlyArray<string> = LANGUAGES.map(([name]) => name);

export default hljs;
