import { useEffect, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import DOMPurify from "dompurify";
import hljs from "./hljs";
import { Marked, type Tokens } from "marked";
import { markHtml } from "./find";

/// Resposta do modelo em markdown de verdade.
///
/// Tres camadas, cada uma com um dono claro:
///
///   1. `marked` transforma o texto em HTML (gfm: tabelas, listas, codigo);
///   2. `highlight.js` pinta os blocos de codigo (subset proprio em `hljs.ts`,
///      so' as linguagens que o projeto usa) e cada bloco ganha cabecalho com
///      linguagem + botao copiar;
///   3. `DOMPurify` **limpa** o resultado — o texto vem de um modelo, entao e'
///      entrada nao confiavel: nada de `onerror`, `javascript:` ou tag fora da
///      lista sobrevive.
///
/// A acao de copiar usa delegacao no container (um listener so para dezenas de
/// blocos), em vez de um handler por botao criado em string HTML.

const ALLOWED_TAGS = [
  "a", "b", "blockquote", "br", "button", "code", "del", "details", "div", "em",
  "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "input", "kbd", "li",
  "ol", "p", "pre", "span", "strong", "sub", "sup", "summary", "table", "tbody",
  "td", "tfoot", "th", "thead", "tr", "ul",
];

const ALLOWED_ATTR = [
  "class", "href", "title", "alt", "src", "type", "checked", "disabled",
  "data-copy", "aria-label", "rel", "target", "align", "start",
];

/// Instancia do DOMPurify ligada a um DOM real.
///
/// No navegador (e no jsdom do smoke) o import ja vem pronto; em ambiente sem
/// `window` o modulo devolve a **fabrica**, e ai ela e chamada com o `window`.
type PurifyInstance = { sanitize: (dirty: string, cfg: unknown) => string };
function purifier(): PurifyInstance | null {
  const anyPurify = DOMPurify as unknown as Partial<PurifyInstance> &
    ((win: Window) => PurifyInstance);
  if (typeof anyPurify.sanitize === "function") return anyPurify as PurifyInstance;
  if (typeof window !== "undefined") return anyPurify(window);
  return null;
}

/// Escapa o que vai dentro de `<pre><code>` antes de pintar.
function escapeHtml(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/// Pinta o codigo com `highlight.js` quando a linguagem e conhecida.
///
/// Linguagem desconhecida ou ausente cai no escape puro: o bloco continua
/// legivel em vez de virar texto solto.
function highlight(code: string, lang: string): string {
  const name = lang.split(/[\s,]/)[0].toLowerCase();
  if (name && hljs.getLanguage(name)) {
    try {
      return hljs.highlight(code, { language: name, ignoreIllegals: true }).value;
    } catch {
      /* linguagem com gramatica quebrada: cai no escape */
    }
  }
  return escapeHtml(code);
}

function createMarked(copyLabel: string): Marked {
  const copy = escapeHtml(copyLabel);
  return new Marked({
    gfm: true,
    breaks: true,
    renderer: {
      /// Bloco de codigo: cabecalho (linguagem + copiar) e o `<pre>` real.
      code(token: Tokens.Code): string {
        const lang = (token.lang || "").trim();
        const label = lang || "text";
        const body = highlight(token.text, lang);
        return (
          `<div class="md-code">` +
          `<div class="md-code__bar">` +
          `<span class="md-code__lang">${escapeHtml(label)}</span>` +
          `<button type="button" class="md-code__copy" data-copy="1"` +
          ` aria-label="${copy}" title="${copy}">${copy}</button>` +
          `</div>` +
          `<pre><code class="hljs language-${escapeHtml(label)}">${body}</code></pre>` +
          `</div>`
        );
      },
      /// Link externo abre fora e sem `opener` (o `href` ja foi validado pelo
      /// DOMPurify; `javascript:` e `data:` nao passam).
      link(token: Tokens.Link): string {
        const href = token.href || "";
        const external = /^https?:\/\//i.test(href);
        const attrs = external ? ` target="_blank" rel="noopener noreferrer nofollow"` : "";
        const title = token.title ? ` title="${escapeHtml(token.title)}"` : "";
        const inner = this.parser.parseInline(token.tokens);
        return `<a href="${escapeHtml(href)}"${title}${attrs}>${inner}</a>`;
      },
      /// Tabela dentro de um container que rola na horizontal (thread estreita).
      table(token: Tokens.Table): string {
        const head = token.header
          .map((c) => `<th>${this.parser.parseInline(c.tokens)}</th>`)
          .join("");
        const body = token.rows
          .map(
            (row) =>
              `<tr>${row
                .map((c) => `<td>${this.parser.parseInline(c.tokens)}</td>`)
                .join("")}</tr>`
          )
          .join("");
        return `<div class="md-table"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
      },
    },
  });
}

export interface MarkdownProps {
  text: string;
  className?: string;
  /// Termo de busca interno (Ctrl+F): pinta as ocorrencias em `<mark>`.
  query?: string;
}

export function Markdown({ text, className, query }: MarkdownProps) {
  const ref = useRef<HTMLDivElement>(null);
  // Os rotulos do botao vem do i18n: um bloco de codigo em pt-BR nao pode
  // dizer "copy" em ingles. `useTranslation` e' seguro mesmo sem provider
  // (devolve a chave), entao o design-system pode renderizar avulso.
  const { t } = useTranslation();
  const copyLabel = t("app.thread.copy", { defaultValue: "Copy" }) as string;
  const copiedLabel = t("app.thread.copied", { defaultValue: "Copied" }) as string;
  // O rotulo "copiado" e' lido no clique (listener de delegacao, criado uma vez):
  // guardar em ref evita recriar o listener a cada troca de idioma.
  const copiedRef = useRef(copiedLabel);
  copiedRef.current = copiedLabel;
  const md = useMemo(() => createMarked(copyLabel), [copyLabel]);

  const html = useMemo(() => {
    const raw = md.parse(String(text || "")) as string;
    const p = purifier();
    if (!p) return escapeHtml(raw);
    return p.sanitize(raw, {
      ALLOWED_TAGS,
      ALLOWED_ATTR,
      ALLOW_DATA_ATTR: false,
      FORBID_TAGS: ["style", "script", "iframe", "form", "object", "embed"],
      FORBID_ATTR: ["style", "onerror", "onload", "onclick"],
    });
  }, [md, text]);

  // O realce da busca e' uma segunda passada sobre o HTML ja sanitizado: pintar
  // depois garante que `<mark>` nao passa pelo `DOMPurify` (que o removeria do
  // ALLOWED_TAGS) e que o texto de origem continua intacto para a proxima busca.
  const marked = useMemo(() => markHtml(html, query || ""), [html, query]);

  // Um listener para todos os blocos: o clique em `[data-copy]` copia o texto
  // do `<pre>` irmão e troca o rotulo por 1.2s (feedback sem re-render).
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const onClick = (ev: MouseEvent): void => {
      const target = ev.target as HTMLElement | null;
      const btn = target?.closest?.("[data-copy]") as HTMLElement | null;
      if (!btn) return;
      const block = btn.closest(".md-code");
      const code = block?.querySelector("pre code")?.textContent ?? "";
      const done = (): void => {
        const old = btn.textContent || "";
        btn.textContent = copiedRef.current;
        window.setTimeout(() => {
          btn.textContent = old;
        }, 1200);
      };
      const clip = navigator.clipboard;
      if (clip && typeof clip.writeText === "function") {
        clip.writeText(code).then(done).catch(() => undefined);
      }
    };
    el.addEventListener("click", onClick);
    return () => el.removeEventListener("click", onClick);
  }, [html]);

  return (
    <div
      ref={ref}
      className={className ? `md ${className}` : "md"}
      dangerouslySetInnerHTML={{ __html: marked }}
    />
  );
}
