// Verifica que TODO nome logico em src/ui/Icon.jsx existe em @iconify-json/solar.
// Roda sem bundler: falha com exit 1 listando o que falta.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const solar = require("@iconify-json/solar/icons.json");

const src = readFileSync(new URL("../src/ui/Icon.jsx", import.meta.url), "utf8");
const body = src.slice(src.indexOf("const NAMES = {"), src.indexOf("};", src.indexOf("const NAMES = {")));
const pairs = [...body.matchAll(/^\s*(\w+):\s*"([^"]+)"/gm)].map((m) => [m[1], m[2]]);

if (pairs.length === 0) {
  console.error("nenhum icone encontrado em Icon.jsx");
  process.exit(1);
}

const missing = pairs.filter(([, id]) => !solar.icons[id]);
if (missing.length) {
  console.error(`icones ausentes no @iconify-json/solar (${missing.length}):`);
  for (const [key, id] of missing) console.error(`  ${key} -> ${id}`);
  process.exit(1);
}

console.log(`ok: ${pairs.length} icones solar resolvidos (${solar.width}x${solar.height})`);
