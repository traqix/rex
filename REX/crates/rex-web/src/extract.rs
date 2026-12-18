//! Extrator de texto principal, sem dependencia de DOM (ADR-007).
//!
//! Remove `script/style/noscript/svg/template`, comentarios e a moldura
//! (`nav/footer/aside/header/form`): o **texto** da moldura sai, os **links** ficam (ADR-008).
//! Converte titulos, listas, paragrafos e `pre` em markdown leve e resolve links relativos.

/// Link coletado durante a extracao.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Link {
    pub text: String,
    pub href: String,
}

/// Resultado da extracao.
#[derive(Debug, Clone, Default)]
pub struct Document {
    pub title: String,
    /// Texto limpo em markdown leve.
    pub text: String,
    pub links: Vec<Link>,
    /// Quantos elementos foram descartados (diagnostico).
    pub dropped: usize,
}

const SKIP_TAGS: [&str; 6] = ["script", "style", "noscript", "svg", "template", "iframe"];
const BOILER_TAGS: [&str; 5] = ["nav", "footer", "aside", "header", "form"];
const VOID_TAGS: [&str; 13] = [
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
    "track",
];
const BLOCK_TAGS: [&str; 21] = [
    "p",
    "div",
    "section",
    "article",
    "main",
    "ul",
    "ol",
    "table",
    "tr",
    "blockquote",
    "figure",
    "figcaption",
    "dl",
    "dt",
    "dd",
    "body",
    "html",
    "head",
    "title",
    "br",
    "hr",
];
const HEADINGS: [&str; 6] = ["h1", "h2", "h3", "h4", "h5", "h6"];

/// Extrai titulo, texto e links de um HTML.
pub fn extract(html: &str, base_url: &str) -> Document {
    let mut st = State::new(base_url);
    st.run(html);
    st.finish()
}

struct State<'a> {
    base_url: &'a str,
    out: String,
    title: String,
    skip_depth: i32,
    boiler_depth: i32,
    in_pre: bool,
    pre_buf: String,
    current_heading: Option<String>,
    heading_buf: String,
    in_title: bool,
    in_li: bool,
    li_buf: String,
    links: Vec<Link>,
    pending_href: String,
    anchor_buf: String,
    in_anchor: bool,
    dropped: usize,
}

impl<'a> State<'a> {
    fn new(base_url: &'a str) -> Self {
        Self {
            base_url,
            out: String::new(),
            title: String::new(),
            skip_depth: 0,
            boiler_depth: 0,
            in_pre: false,
            pre_buf: String::new(),
            current_heading: None,
            heading_buf: String::new(),
            in_title: false,
            in_li: false,
            li_buf: String::new(),
            links: Vec::new(),
            pending_href: String::new(),
            anchor_buf: String::new(),
            in_anchor: false,
            dropped: 0,
        }
    }

    fn finish(mut self) -> Document {
        self.flush_text();
        let text = tidy(&self.out);
        Document {
            title: self.title.trim().to_string(),
            text,
            links: dedup_links(self.links),
            dropped: self.dropped,
        }
    }

    fn run(&mut self, html: &str) {
        let bytes = html.as_bytes();
        let mut i = 0usize;
        while i < bytes.len() {
            if bytes[i] == b'<' {
                if html[i..].starts_with("<!--") {
                    match html[i..].find("-->") {
                        Some(end) => {
                            i += end + 3;
                            self.dropped += 1;
                        }
                        None => break,
                    }
                    continue;
                }
                if let Some(next) = self.handle_tag(html, i) {
                    i = next;
                    continue;
                }
                // `<` solto no texto
                self.push_text("<");
                i += 1;
                continue;
            }
            let next = html[i..].find('<').map(|p| i + p).unwrap_or(html.len());
            let chunk = &html[i..next];
            self.push_text(&decode_entities(chunk));
            i = next;
        }
    }

    /// Processa a tag em `start` e devolve o indice seguinte (ou `None` se nao e tag).
    fn handle_tag(&mut self, html: &str, start: usize) -> Option<usize> {
        let close = find_tag_end(html, start)?;
        let inner = &html[start + 1..close];
        let inner = inner.trim_start();
        let (is_close, body) = match inner.strip_prefix('/') {
            Some(rest) => (true, rest.trim_start()),
            None => (false, inner),
        };
        let body = body.trim_end_matches('/').trim_end();
        let body = if !is_close {
            strip_attrs_selfclose(body)
        } else {
            body
        };
        let raw_name: String = body
            .chars()
            .take_while(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == ':')
            .collect();
        let name = raw_name.to_ascii_lowercase();
        let attrs = attr_map(inner);
        let next = if is_close {
            self.end_tag(&name);
            close + 1
        } else {
            self.start_tag(&name, &attrs);
            // script/style: consome o conteudo ate `</nome>` (o JS tem `<` que
            // nao e tag), fecha a tag (para zerar skip_depth) e devolve o indice
            // depois do fechamento.
            if name == "script" || name == "style" {
                let tail = html[close..].to_ascii_lowercase();
                let after = match tail.find(&format!("</{name}")) {
                    Some(rel) => {
                        let end = close + rel;
                        match html[end..].find('>') {
                            Some(gt) => end + gt + 1,
                            None => html.len(),
                        }
                    }
                    None => html.len(),
                };
                self.end_tag(&name);
                after
            } else {
                close + 1
            }
        };
        Some(next)
    }

    fn start_tag(&mut self, name: &str, attrs: &[(String, String)]) {
        // <title> e capturado sempre, mesmo dentro de areas descartadas
        if name == "title" {
            self.in_title = true;
            return;
        }
        if name == "meta" {
            return;
        }
        if VOID_TAGS.contains(&name) {
            if name == "br" && !self.in_pre {
                self.push_text("\n");
            }
            if name == "img" {
                if let Some(alt) = attr(attrs, "alt") {
                    self.push_text(&format!(" [{alt}] "));
                }
            }
            return;
        }
        if SKIP_TAGS.contains(&name) {
            self.skip_depth += 1;
            self.dropped += 1;
            return;
        }
        if BOILER_TAGS.contains(&name) {
            self.boiler_depth += 1;
            self.dropped += 1;
        }
        if name == "pre" {
            self.in_pre = true;
            self.pre_buf.clear();
            return;
        }
        if name == "a" {
            if let Some(href) = attr(attrs, "href") {
                if let Some(abs) = resolve_url(self.base_url, &href) {
                    self.pending_href = abs;
                    self.in_anchor = true;
                    self.anchor_buf.clear();
                }
            }
            return;
        }
        if HEADINGS.contains(&name) {
            let level = name[1..].parse::<usize>().unwrap_or(1);
            self.current_heading = Some("#".repeat(level));
            self.heading_buf.clear();
            return;
        }
        if name == "li" {
            self.in_li = true;
            self.li_buf.clear();
            return;
        }
        if name == "tr" {
            self.push_text("\n| ");
            return;
        }
        if name == "td" || name == "th" {
            self.push_text(" ");
            return;
        }
        if BLOCK_TAGS.contains(&name) && !self.in_pre {
            self.push_text("\n");
        }
    }

    fn end_tag(&mut self, name: &str) {
        if name == "title" {
            self.in_title = false;
            return;
        }
        if SKIP_TAGS.contains(&name) {
            self.skip_depth = (self.skip_depth - 1).max(0);
            return;
        }
        if BOILER_TAGS.contains(&name) {
            self.boiler_depth = (self.boiler_depth - 1).max(0);
            return;
        }
        if name == "pre" && self.in_pre {
            self.in_pre = false;
            let body = std::mem::take(&mut self.pre_buf);
            self.out.push_str("\n```\n");
            self.out.push_str(body.trim_end_matches('\n'));
            self.out.push_str("\n```\n");
            return;
        }
        if HEADINGS.contains(&name) {
            if let Some(hashes) = self.current_heading.take() {
                let body = std::mem::take(&mut self.heading_buf);
                let body = body.split_whitespace().collect::<Vec<_>>().join(" ");
                if !body.is_empty() {
                    self.out.push_str(&format!("\n{hashes} {body}\n"));
                }
            }
            return;
        }
        if name == "a" && self.in_anchor {
            self.in_anchor = false;
            let text = self
                .anchor_buf
                .split_whitespace()
                .collect::<Vec<_>>()
                .join(" ");
            let href = std::mem::take(&mut self.pending_href);
            self.anchor_buf.clear();
            if !href.is_empty() && !is_noise_scheme(&href) {
                self.links.push(Link {
                    text: text.clone(),
                    href: href.clone(),
                });
                if !text.is_empty() && self.boiler_depth == 0 {
                    self.push_text(&format!(" [{text}]({href}) "));
                }
            } else if !text.is_empty() {
                self.push_text(&text);
            }
            return;
        }
        if name == "li" && self.in_li {
            self.in_li = false;
            let body = std::mem::take(&mut self.li_buf);
            let body = body.split_whitespace().collect::<Vec<_>>().join(" ");
            if !body.is_empty() {
                self.out.push_str(&format!("\n- {body}"));
            }
            return;
        }
        if name == "tr" {
            self.push_text(" |\n");
            return;
        }
        if BLOCK_TAGS.contains(&name) && !self.in_pre {
            self.push_text("\n");
        }
    }

    fn push_text(&mut self, text: &str) {
        if self.in_title {
            self.title.push_str(text);
            return;
        }
        if self.skip_depth > 0 {
            return;
        }
        if self.in_pre {
            self.pre_buf.push_str(text);
            return;
        }
        if self.boiler_depth > 0 {
            // moldura: texto fora, links ja sao capturados em `a`
            return;
        }
        if self.current_heading.is_some() {
            self.heading_buf.push_str(text);
            return;
        }
        if self.in_li {
            self.li_buf.push_str(text);
            return;
        }
        if self.in_anchor {
            self.anchor_buf.push_str(text);
            return;
        }
        self.out.push_str(text);
    }

    fn flush_text(&mut self) {
        if !self.out.ends_with('\n') {
            self.out.push('\n');
        }
    }
}

fn attr<'a>(attrs: &'a [(String, String)], key: &str) -> Option<&'a str> {
    attrs
        .iter()
        .find(|(k, _)| k == key)
        .map(|(_, v)| v.as_str())
}

/// Le `name=value` (aspas simples, duplas ou ausentes) do interior de uma tag.
fn attr_map(inner: &str) -> Vec<(String, String)> {
    let mut out = Vec::new();
    let bytes = inner.as_bytes();
    let mut i = 0usize;
    // pula "<tagName"
    while i < bytes.len() && !bytes[i].is_ascii_whitespace() {
        i += 1;
    }
    while i < bytes.len() {
        while i < bytes.len() && (bytes[i].is_ascii_whitespace() || bytes[i] == b'/') {
            i += 1;
        }
        let key_start = i;
        while i < bytes.len() && bytes[i] != b'=' && !bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        if key_start == i {
            break;
        }
        let key = inner[key_start..i].to_ascii_lowercase();
        while i < bytes.len() && bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        let mut value = String::new();
        if i < bytes.len() && bytes[i] == b'=' {
            i += 1;
            while i < bytes.len() && bytes[i].is_ascii_whitespace() {
                i += 1;
            }
            if i < bytes.len() && (bytes[i] == b'"' || bytes[i] == b'\'') {
                let quote = bytes[i];
                i += 1;
                let val_start = i;
                while i < bytes.len() && bytes[i] != quote {
                    i += 1;
                }
                value = decode_entities(&inner[val_start..i]);
                if i < bytes.len() {
                    i += 1;
                }
            } else {
                let val_start = i;
                while i < bytes.len() && !bytes[i].is_ascii_whitespace() {
                    i += 1;
                }
                value = decode_entities(&inner[val_start..i]);
            }
        }
        out.push((key, value));
    }
    out
}

/// Posicao do `>` que fecha a tag, respeitando aspas.
fn find_tag_end(html: &str, start: usize) -> Option<usize> {
    let bytes = html.as_bytes();
    let mut i = start + 1;
    let mut quote: Option<u8> = None;
    while i < bytes.len() {
        let c = bytes[i];
        match quote {
            Some(q) if c == q => quote = None,
            Some(_) => {}
            None if c == b'"' || c == b'\'' => quote = Some(c),
            None if c == b'>' => return Some(i),
            None => {}
        }
        i += 1;
    }
    None
}

fn strip_attrs_selfclose(body: &str) -> &str {
    body.trim_end_matches('/').trim_end()
}

/// Entidades HTML nomeadas mais comuns + numericas (`&#233;`, `&#xE9;`).
pub fn decode_entities(s: &str) -> String {
    if !s.contains('&') {
        return s.to_string();
    }
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(pos) = rest.find('&') {
        out.push_str(&rest[..pos]);
        rest = &rest[pos..];
        match rest.find(';') {
            Some(semi) if semi <= 10 => {
                let entity = &rest[1..semi];
                match entity {
                    "amp" => out.push('&'),
                    "lt" => out.push('<'),
                    "gt" => out.push('>'),
                    "quot" => out.push('"'),
                    "apos" => out.push('\''),
                    "nbsp" => out.push(' '),
                    "hellip" => out.push('…'),
                    "mdash" => out.push('—'),
                    "ndash" => out.push('–'),
                    "copy" => out.push('©'),
                    other => match named_entity(other).or_else(|| decode_numeric(other)) {
                        Some(ch) => out.push(ch),
                        None => {
                            out.push('&');
                            out.push_str(other);
                            out.push(';');
                        }
                    },
                }
                rest = &rest[semi + 1..];
            }
            _ => {
                out.push('&');
                rest = &rest[1..];
            }
        }
    }
    out.push_str(rest);
    out
}

/// Entidades nomeadas usadas em paginas em portugues/espanhol/ingles.
///
/// O HTML4 tinha ~252; aqui ficam as que aparecem em texto real. O resto cai em
/// `decode_numeric` ou e preservado como veio (nunca inventa caractere).
fn named_entity(entity: &str) -> Option<char> {
    let ch = match entity {
        "aacute" => 'á',
        "agrave" => 'à',
        "acirc" => 'â',
        "atilde" => 'ã',
        "auml" => 'ä',
        "Aacute" => 'Á',
        "Agrave" => 'À',
        "Acirc" => 'Â',
        "Atilde" => 'Ã',
        "eacute" => 'é',
        "egrave" => 'è',
        "ecirc" => 'ê',
        "euml" => 'ë',
        "Eacute" => 'É',
        "Ecirc" => 'Ê',
        "iacute" => 'í',
        "igrave" => 'ì',
        "icirc" => 'î',
        "iuml" => 'ï',
        "Iacute" => 'Í',
        "oacute" => 'ó',
        "ograve" => 'ò',
        "ocirc" => 'ô',
        "otilde" => 'õ',
        "ouml" => 'ö',
        "Oacute" => 'Ó',
        "Ocirc" => 'Ô',
        "Otilde" => 'Õ',
        "uacute" => 'ú',
        "ugrave" => 'ù',
        "ucirc" => 'û',
        "uuml" => 'ü',
        "Uacute" => 'Ú',
        "ccedil" => 'ç',
        "Ccedil" => 'Ç',
        "ntilde" => 'ñ',
        "Ntilde" => 'Ñ',
        "szlig" => 'ß',
        "laquo" => '«',
        "raquo" => '»',
        "ldquo" => '“',
        "rdquo" => '”',
        "lsquo" => '‘',
        "rsquo" => '’',
        "trade" => '™',
        "reg" => '®',
        "deg" => '°',
        "middot" => '·',
        "bull" => '•',
        "euro" => '€',
        "pound" => '£',
        "yen" => '¥',
        "sect" => '§',
        "para" => '¶',
        "times" => '×',
        "divide" => '÷',
        "plusmn" => '±',
        "frac12" => '½',
        "sup2" => '²',
        "sup3" => '³',
        "micro" => 'µ',
        "larr" => '←',
        "rarr" => '→',
        "uarr" => '↑',
        "darr" => '↓',
        "harr" => '↔',
        _ => return None,
    };
    Some(ch)
}

fn decode_numeric(entity: &str) -> Option<char> {
    let body = entity.strip_prefix('#')?;
    let code = if let Some(hex) = body.strip_prefix('x').or_else(|| body.strip_prefix('X')) {
        u32::from_str_radix(hex, 16).ok()?
    } else {
        body.parse::<u32>().ok()?
    };
    char::from_u32(code)
}

fn is_noise_scheme(href: &str) -> bool {
    let low = href.to_ascii_lowercase();
    low.starts_with("javascript:")
        || low.starts_with("mailto:")
        || low.starts_with("tel:")
        || low.starts_with("data:")
}

/// Resolve `href` contra a URL base; recusa esquemas ruidosos e `#`.
pub fn resolve_url(base: &str, href: &str) -> Option<String> {
    let href = href.trim();
    if href.is_empty() || href.starts_with('#') || is_noise_scheme(href) {
        return None;
    }
    let low = href.to_ascii_lowercase();
    if low.starts_with("http://") || low.starts_with("https://") {
        return Some(href.to_string());
    }
    let (scheme, rest) = base.split_once("://")?;
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    if let Some(protocol_rel) = href.strip_prefix("//") {
        return Some(format!("{scheme}://{protocol_rel}"));
    }
    if href.starts_with('/') {
        let joined = normalize_dots(href);
        return Some(format!("{scheme}://{authority}{joined}"));
    }
    // relativo ao diretorio da base
    let base_path = rest.strip_prefix(authority).unwrap_or("/");
    let base_path = base_path.split(['?', '#']).next().unwrap_or("/");
    let dir = match base_path.rfind('/') {
        Some(i) => &base_path[..=i],
        None => "/",
    };
    let joined = normalize_dots(&format!("{dir}{href}"));
    Some(format!("{scheme}://{authority}{joined}"))
}

/// Resolve `.` e `..` num caminho absoluto (`/a/b/../c` -> `/a/c`).
///
/// Fora do escopo (query/fragmento) e conservado como veio.
fn normalize_dots(path: &str) -> String {
    let (path_only, tail) = match path.find(['?', '#']) {
        Some(i) => (&path[..i], &path[i..]),
        None => (path, ""),
    };
    let mut stack: Vec<&str> = Vec::new();
    let trailing_slash = path_only.ends_with('/');
    for seg in path_only.split('/') {
        match seg {
            "" | "." => {}
            ".." => {
                stack.pop();
            }
            other => stack.push(other),
        }
    }
    let mut out = String::from("/");
    out.push_str(&stack.join("/"));
    if trailing_slash && !out.ends_with('/') {
        out.push('/');
    }
    out.push_str(tail);
    out
}

fn dedup_links(links: Vec<Link>) -> Vec<Link> {
    let mut out: Vec<Link> = Vec::new();
    for l in links {
        if l.href.is_empty() {
            continue;
        }
        if out.iter().any(|x| x.href == l.href) {
            continue;
        }
        out.push(l);
    }
    out
}

/// Colapsa linhas em branco repetidas e espacos no fim das linhas.
fn tidy(text: &str) -> String {
    let mut lines: Vec<String> = Vec::new();
    let mut blank = 0usize;
    for raw in text.lines() {
        let line = raw.trim_end();
        if line.trim().is_empty() {
            blank += 1;
            if blank > 2 {
                continue;
            }
            lines.push(String::new());
        } else {
            blank = 0;
            lines.push(line.to_string());
        }
    }
    lines.join("\n").trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    const PAGE: &str = r#"<!DOCTYPE html><html><head>
        <title>Guia de Rate Limit</title>
        <meta charset="utf-8">
        <style>body{color:red}</style>
        <script>var segredo = 42;</script>
      </head><body>
      <nav><a href="/inicio">Inicio</a><a href="/docs">Docs</a></nav>
      <!-- comentario que nao deve sair -->
      <article><h1>Guia de Rate Limit</h1>
      <p>O limite &eacute; 429 e a espera &eacute; sugerida no header.</p>
      <ul><li>Retry-After</li><li>Backoff exponencial</li></ul>
      <pre>let w = 2;</pre>
      <a href="../api/retry">Ver retry</a>
      </article>
      <footer>Rodape da pagina</footer>
      </body></html>"#;

    fn doc() -> Document {
        extract(PAGE, "https://exemplo.com/docs/guia")
    }

    #[test]
    fn titulo_e_texto_principal() {
        let d = doc();
        assert_eq!(d.title, "Guia de Rate Limit");
        assert!(d.text.contains("429"), "{}", d.text);
        assert!(d.text.contains("Retry-After"));
        assert!(d.text.contains("# Guia de Rate Limit"), "{}", d.text);
    }

    #[test]
    fn script_style_e_comentario_nao_saem() {
        let d = doc();
        assert!(!d.text.contains("segredo"), "{}", d.text);
        assert!(!d.text.contains("color:red"));
        assert!(!d.text.contains("comentario que nao"));
    }

    #[test]
    fn moldura_sai_mas_os_links_ficam() {
        let d = doc();
        assert!(!d.text.contains("Rodape da pagina"), "{}", d.text);
        assert!(!d.text.contains("Inicio"));
        let hrefs: Vec<&str> = d.links.iter().map(|l| l.href.as_str()).collect();
        assert!(hrefs.contains(&"https://exemplo.com/inicio"), "{hrefs:?}");
        assert!(
            hrefs.contains(&"https://exemplo.com/api/retry"),
            "{hrefs:?}"
        );
    }

    #[test]
    fn pre_e_lista_viram_markdown() {
        let d = doc();
        assert!(d.text.contains("```"), "{}", d.text);
        assert!(d.text.contains("let w = 2;"));
        assert!(d.text.contains("- Retry-After"));
    }

    #[test]
    fn entidades_sao_decodificadas() {
        assert_eq!(decode_entities("a &amp; b &#233; &eacute;"), "a & b é é");
        assert_eq!(decode_entities("&lt;tag&gt;"), "<tag>");
        assert_eq!(decode_entities("so & desconhecido"), "so & desconhecido");
    }

    #[test]
    fn resolve_url_relativo_e_protocolo() {
        let base = "https://exemplo.com/docs/guia";
        assert_eq!(resolve_url(base, "/x").unwrap(), "https://exemplo.com/x");
        assert_eq!(
            resolve_url(base, "//cdn.test/a.js").unwrap(),
            "https://cdn.test/a.js"
        );
        assert_eq!(
            resolve_url(base, "../api/retry").unwrap(),
            "https://exemplo.com/api/retry"
        );
        assert!(resolve_url(base, "javascript:void(0)").is_none());
        assert!(resolve_url(base, "#topo").is_none());
    }

    #[test]
    fn imagens_trazem_o_alt() {
        let d = extract(
            "<p>Veja <img alt=\"grafico de 429\" src=x.png> agora</p>",
            "https://e.test/",
        );
        assert!(d.text.contains("grafico de 429"), "{}", d.text);
    }
}
