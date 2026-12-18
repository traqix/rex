// Busca dentro da thread: realce de ocorrencias no texto renderizado.
//
// A busca e' do tipo "ache e mostre": nao filtra nada, pinta o que casa e deixa
// a pessoa pular entre as ocorrencias. Sao dois caminhos porque ha dois tipos de
// texto na thread:
//
//   * markdown ja convertido em HTML -> `markMatches` mexe nos nos de texto do
//     DOM (dentro de um container temporario, antes de virar string de novo);
//   * texto puro (a bolha do pedido) -> `splitMatch` devolve os pedacos, e o
//     React monta `<mark>` sozinho.
//
// Nada aqui conhece estado do app: `query` entra, numero de ocorrencias sai.

/// Tamanho minimo da busca: 1 letra pinta metade da tela e nao ajuda ninguem.
export const MIN_QUERY = 2;

/// Escapa o texto para virar padrao literal de expressao regular.
function escapeRe(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/// Monta o padrao da busca (literal, sem diferenciar maiuscula).
export function queryPattern(query: string): RegExp | null {
  const q = String(query || "").trim();
  if (q.length < MIN_QUERY) return null;
  return new RegExp(escapeRe(q), "gi");
}

/// Pedacos de um texto puro, marcando o que casa com a busca.
///
/// Devolve `[{ text, hit }]`: o componente desenha `<mark>` quando `hit`. Sem
/// busca (ou busca curta) devolve um pedaco unico, para o caso comum nao pagar
/// nada.
export function splitMatch(text: string, query: string): Array<{ text: string; hit: boolean }> {
  const raw = String(text || "");
  const re = queryPattern(query);
  if (!re || !raw) return [{ text: raw, hit: false }];

  const out: Array<{ text: string; hit: boolean }> = [];
  let last = 0;
  re.lastIndex = 0;
  for (let m = re.exec(raw); m; m = re.exec(raw)) {
    if (m.index > last) out.push({ text: raw.slice(last, m.index), hit: false });
    out.push({ text: m[0], hit: true });
    last = m.index + m[0].length;
    // Casamento vazio (padrao sem largura) nao existe aqui: `re` e' literal com
    // pelo menos MIN_QUERY chars, entao nao ha risco de laco infinito.
    if (m[0].length === 0) re.lastIndex++;
  }
  if (last < raw.length) out.push({ text: raw.slice(last), hit: false });
  return out;
}

/// Envolve as ocorrencias dentro de um DOM ja montado em `<mark class="md-hit">`.
///
/// Os nos de texto sao coletados ANTES de qualquer alteracao (mexer na arvore
/// durante o `TreeWalker` invalida a iteracao) e cada um e' substituido por um
/// fragmento. Devolve o total de marcas criadas.
export function markMatches(root: HTMLElement, query: string): number {
  const re = queryPattern(query);
  if (!re) return 0;

  const walker = root.ownerDocument.createTreeWalker(root, 4 /* SHOW_TEXT */);
  const nodes: Text[] = [];
  for (let n = walker.nextNode(); n; n = walker.nextNode()) nodes.push(n as Text);

  let total = 0;
  for (const node of nodes) {
    const text = node.nodeValue || "";
    re.lastIndex = 0;
    if (!re.test(text)) continue;

    const frag = root.ownerDocument.createDocumentFragment();
    let last = 0;
    re.lastIndex = 0;
    for (let m = re.exec(text); m; m = re.exec(text)) {
      if (m.index > last) frag.appendChild(root.ownerDocument.createTextNode(text.slice(last, m.index)));
      const mark = root.ownerDocument.createElement("mark");
      mark.className = "md-hit";
      mark.dataset.hit = String(total++);
      mark.textContent = m[0];
      frag.appendChild(mark);
      last = m.index + m[0].length;
    }
    if (last < text.length) frag.appendChild(root.ownerDocument.createTextNode(text.slice(last)));
    node.parentNode?.replaceChild(frag, node);
  }
  return total;
}

/// Aplica o realce num HTML **ja sanitizado** e devolve o HTML de volta.
///
/// Usa um `<div>` solto: o `Markdown` so' pede o realce no proprio texto, e o
/// resultado volta como string para o `dangerouslySetInnerHTML`. Sem `document`
/// (render no servidor) devolve o HTML intacto — a thread degrada para "sem
/// realce", nunca para tela em branco.
export function markHtml(html: string, query: string): string {
  if (!queryPattern(query)) return html;
  if (typeof document === "undefined") return html;
  const box = document.createElement("div");
  box.innerHTML = html;
  if (!markMatches(box, query)) return html;
  return box.innerHTML;
}
