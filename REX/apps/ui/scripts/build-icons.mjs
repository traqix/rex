// Gera src/ui/solar-subset.json com SO os glifos usados por src/ui/Icon.tsx.
//
// O `@iconify-json/solar/icons.json` completo tem ~10.400 icones (13 MB): importar
// direto joga tudo no bundle. Aqui lemos os nomes do proprio Icon.tsx, recortamos
// o subconjunto e falhamos se algum nome nao existir no pacote (pega typo no build).
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const solar = require("@iconify-json/solar/icons.json");

const iconeSrc = readFileSync(new URL("../src/ui/Icon.tsx", import.meta.url), "utf8");
const bloco = iconeSrc.slice(
  iconeSrc.indexOf("const NAMES = {"),
  iconeSrc.indexOf("};", iconeSrc.indexOf("const NAMES = {"))
);
const pares = [...bloco.matchAll(/^\s*(\w+):\s*"([^"]+)"/gm)].map((m) => [m[1], m[2]]);

if (pares.length === 0) {
  console.error("nenhum icone encontrado em Icon.tsx");
  process.exit(1);
}

const ausentes = pares.filter(([, id]) => !solar.icons[id]);
if (ausentes.length) {
  console.error(`icones ausentes no @iconify-json/solar (${ausentes.length}):`);
  for (const [key, id] of ausentes) console.error(`  ${key} -> ${id}`);
  process.exit(1);
}

const icons = {};
for (const [, id] of pares) icons[id] = solar.icons[id];

const subset = {
  prefix: "solar",
  width: solar.width,
  height: solar.height,
  icons,
};
const out = new URL("../src/ui/solar-subset.json", import.meta.url);
writeFileSync(out, `${JSON.stringify(subset)}\n`);
console.log(`subset: ${Object.keys(icons).length} glifos -> src/ui/solar-subset.json`);
