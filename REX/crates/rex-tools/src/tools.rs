//! Handlers das ferramentas. Cada um devolve `ToolOutput`: texto + grants + sinais de
//! novidade/acao. Nenhum handler devolve `Err` (ADR-011).

use std::path::Path;

use rex_core::keys::normalize_url;
use rex_core::text::{char_count, truncate_chars};
use rex_core::{FetchRequest, Grant};
use rex_readstate::coverage::{Coverage, Gate};
use rex_readstate::keys::{file_key, web_key};
use rex_readstate::policy::{gate_message, read_coverage};

use crate::diff;
use crate::registry::{relative_path, resolve_in_workspace, ToolContext, ToolOutput};
use crate::spill::{spill_output, spill_web_raw};
use rex_web::charset::decode as decode_charset;
use rex_web::{extract, format_for_llm, select, to_blocks, validate_url};

const SKIP_DIRS: [&str; 6] = [".git", "target", "node_modules", ".rex", ".venv", "dist"];
const MAX_SEARCH_FILES: usize = 4_000;
const MAX_FILE_BYTES: u64 = 2_000_000;

/// Ponto de entrada: despacha uma chamada do modelo.
///
/// Erro de argumento/arquivo/rede vira texto em `ToolOutput.content`.
pub fn dispatch(
    ctx: &ToolContext,
    name: &str,
    args: &serde_json::Value,
    cov: &Coverage,
) -> ToolOutput {
    match name {
        "list_files" => list_files(ctx, args),
        "read_file" => read_file(ctx, args, cov),
        "read_files" => read_files(ctx, args, cov),
        "search_text" => search_text(ctx, args),
        "write_file" => write_file(ctx, args),
        "edit_file" => edit_file(ctx, args),
        "run_command" => run_command(ctx, args),
        "web_fetch" => web_fetch(ctx, args, cov),
        "batch" => crate::batch::run(ctx, args, cov),
        "send_message" => crate::bus::send(ctx, args),
        "read_messages" => crate::bus::read(ctx, args),
        other => ToolOutput::failure(other, "ferramenta desconhecida"),
    }
}

fn s<'a>(args: &'a serde_json::Value, key: &str) -> Option<&'a str> {
    args.get(key).and_then(|v| v.as_str())
}

fn u(args: &serde_json::Value, key: &str) -> Option<u32> {
    args.get(key).and_then(|v| v.as_u64()).map(|v| v as u32)
}

fn b(args: &serde_json::Value, key: &str) -> bool {
    args.get(key).and_then(|v| v.as_bool()).unwrap_or(false)
}

fn list_files(ctx: &ToolContext, args: &serde_json::Value) -> ToolOutput {
    let rel = s(args, "path").unwrap_or("");
    let base = match resolve_in_workspace(ctx.root(), rel) {
        Ok(p) => p,
        Err(e) => return ToolOutput::failure("list_files", e),
    };
    let pattern = s(args, "pattern").map(|p| p.to_lowercase());
    let recursive = b(args, "recursive");
    let mut out = String::new();
    let mut count = 0usize;
    let mut stack = vec![base.clone()];
    while let Some(dir) = stack.pop() {
        let entries = match std::fs::read_dir(&dir) {
            Ok(e) => e,
            Err(_) => continue,
        };
        let mut items: Vec<(bool, String, std::path::PathBuf)> = Vec::new();
        for entry in entries.flatten() {
            let path = entry.path();
            let name = entry.file_name().to_string_lossy().to_string();
            let is_dir = entry.metadata().map(|m| m.is_dir()).unwrap_or(false);
            if is_dir && (SKIP_DIRS.contains(&name.as_str()) || name.starts_with('.')) {
                continue;
            }
            items.push((is_dir, name, path));
        }
        items.sort_by(|a, b| a.1.cmp(&b.1));
        for (is_dir, name, path) in items {
            if is_dir {
                out.push_str(&format!("DIR  {}\n", relative_path(ctx.root(), &path)));
                if recursive {
                    stack.push(path);
                }
                continue;
            }
            if let Some(p) = &pattern {
                if !name.to_lowercase().contains(p) {
                    continue;
                }
            }
            count += 1;
            let size = std::fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
            out.push_str(&format!(
                "FILE {} ({size} bytes)\n",
                relative_path(ctx.root(), &path)
            ));
            if count >= 400 {
                out.push_str("[lista truncada em 400 arquivos]\n");
                break;
            }
        }
    }
    if out.trim().is_empty() {
        return ToolOutput::text("(vazio)");
    }
    ToolOutput::text(truncate_chars(&out, ctx.cfg.max_result_chars).to_string())
}

/// Le um arquivo e devolve a faixa pedida numerada, com gate de cobertura.
fn read_file(ctx: &ToolContext, args: &serde_json::Value, cov: &Coverage) -> ToolOutput {
    let rel = match s(args, "path") {
        Some(p) if !p.trim().is_empty() => p,
        _ => return ToolOutput::failure("read_file", "argumento 'path' obrigatorio"),
    };
    let abs = match resolve_in_workspace(ctx.root(), rel) {
        Ok(p) => p,
        Err(e) => return ToolOutput::failure("read_file", e),
    };
    let body = match std::fs::read_to_string(&abs) {
        Ok(c) => c,
        Err(e) => return ToolOutput::failure("read_file", format!("{rel}: {e}")),
    };
    let lines: Vec<&str> = body.lines().collect();
    let total = lines.len() as u32;
    let key = file_key(rel);
    match read_coverage(cov, &key, u(args, "offset"), u(args, "limit"), total) {
        Gate::Blocked(_) => {
            return ToolOutput::blocked(
                gate_message(&Gate::Blocked(read_block_reason(cov, &key, args, total)))
                    .unwrap_or_else(|| format!("LEITURA BLOQUEADA: {key} ja entregue")),
            );
        }
        Gate::Allow => {}
    }
    let from = u(args, "offset").unwrap_or(1).max(1);
    let to = match u(args, "limit") {
        Some(l) => from
            .saturating_add(l.saturating_sub(1))
            .min(total.max(from)),
        None => total.max(from),
    };
    let (content, delivered_to) = render_range(&lines, from, to, ctx.cfg.max_result_chars);
    ToolOutput {
        content,
        grants: vec![Grant {
            key,
            from,
            to: delivered_to,
            total,
        }],
        novelty: true,
        action: false,
        blocked: false,
        approval_denied: false,
        cached: false,
        diff: None,
    }
}

fn read_block_reason(cov: &Coverage, key: &str, args: &serde_json::Value, total: u32) -> String {
    let from = u(args, "offset").unwrap_or(1).max(1);
    let to = match u(args, "limit") {
        Some(l) => from
            .saturating_add(l.saturating_sub(1))
            .min(total.max(from)),
        None => total.max(from),
    };
    match rex_readstate::gate_read(cov, key, from, to, total) {
        Gate::Blocked(why) => why,
        Gate::Allow => format!("{key} ja entregue"),
    }
}

/// Numera as linhas de `from..=to`; corta em `max_chars` e informa o resto.
fn render_range(lines: &[&str], from: u32, to: u32, max_chars: usize) -> (String, u32) {
    let mut out = String::new();
    let mut delivered_to = from;
    for n in from..=to {
        let Some(line) = lines.get((n - 1) as usize) else {
            break;
        };
        let row = format!("{n:>5} | {line}\n");
        if char_count(&out) + char_count(&row) > max_chars
            && delivered_to >= from
            && !out.is_empty()
        {
            out.push_str(&format!(
                "[cortado em {n} de {to}; use offset={n} para continuar]\n"
            ));
            break;
        }
        out.push_str(&row);
        delivered_to = n;
    }
    (out, delivered_to)
}

fn read_files(ctx: &ToolContext, args: &serde_json::Value, cov: &Coverage) -> ToolOutput {
    // A faixa de cada arquivo sai de `read_keys` (rex-core): a MESMA traducao que a
    // ancora estrutural usa (F7.23, ADR-040). `paths` aceita string (herda o topo) ou
    // objeto `{"path", "offset", "limit"}` (faixa propria).
    let keys = rex_core::structure::read_keys(args);
    if keys.is_empty() {
        return ToolOutput::failure("read_files", "argumento 'paths' obrigatorio");
    }
    let mut out = String::new();
    let mut grants = Vec::new();
    let mut any = false;
    for key in keys {
        let p = key.path.clone();
        let limit = key
            .to
            .map(|to| to.saturating_sub(key.from).saturating_add(1))
            .unwrap_or(rex_core::structure::READ_FILES_DEFAULT_LIMIT);
        let sub = serde_json::json!({"path": p, "offset": key.from, "limit": limit});
        let res = read_file(ctx, &sub, cov);
        out.push_str(&format!("=== {p} ===\n{}\n", res.content));
        if res.blocked {
            out.push_str("(nao lido: ja entregue ao contexto)\n");
        } else {
            any = true;
        }
        grants.extend(res.grants);
    }
    ToolOutput {
        content: truncate_chars(&out, ctx.cfg.max_result_chars).to_string(),
        grants,
        novelty: any,
        action: false,
        blocked: !any,
        approval_denied: false,
        cached: false,
        diff: None,
    }
}

fn search_text(ctx: &ToolContext, args: &serde_json::Value) -> ToolOutput {
    let pattern = match s(args, "pattern") {
        Some(p) if !p.is_empty() => p.to_string(),
        _ => return ToolOutput::failure("search_text", "argumento 'pattern' obrigatorio"),
    };
    let rel = s(args, "path").unwrap_or("");
    let base = match resolve_in_workspace(ctx.root(), rel) {
        Ok(p) => p,
        Err(e) => return ToolOutput::failure("search_text", e),
    };
    let ignore_case = b(args, "ignore_case");
    let ctx_lines = u(args, "context").unwrap_or(0) as usize;
    let max_results = u(args, "max_results").unwrap_or(200) as usize;
    let needle = if ignore_case {
        pattern.to_lowercase()
    } else {
        pattern.clone()
    };

    let mut files = Vec::new();
    collect_files(&base, &mut files);
    let mut out = String::new();
    let mut hits = 0usize;
    for path in files {
        let Ok(content) = std::fs::read_to_string(&path) else {
            continue;
        };
        let lines: Vec<&str> = content.lines().collect();
        for (i, line) in lines.iter().enumerate() {
            let hay = if ignore_case {
                line.to_lowercase()
            } else {
                line.to_string()
            };
            if !hay.contains(&needle) {
                continue;
            }
            hits += 1;
            let relp = relative_path(ctx.root(), &path);
            let start = i.saturating_sub(ctx_lines);
            let end = (i + ctx_lines).min(lines.len().saturating_sub(1));
            for n in start..=end {
                out.push_str(&format!("{relp}:{}: {}\n", n + 1, lines[n]));
            }
            if ctx_lines > 0 {
                out.push_str("--\n");
            }
            if hits >= max_results {
                out.push_str(&format!("[busca truncada em {max_results} resultados]\n"));
                break;
            }
        }
    }
    if out.is_empty() {
        return ToolOutput::text(format!("nenhuma ocorrencia de '{pattern}'"));
    }
    ToolOutput::text(truncate_chars(&out, ctx.cfg.max_result_chars).to_string())
}

fn collect_files(base: &Path, out: &mut Vec<std::path::PathBuf>) {
    if base.is_file() {
        out.push(base.to_path_buf());
        return;
    }
    let mut stack = vec![base.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            let name = entry.file_name().to_string_lossy().to_string();
            let Ok(meta) = entry.metadata() else { continue };
            if meta.is_dir() {
                if !SKIP_DIRS.contains(&name.as_str()) && !name.starts_with('.') {
                    stack.push(path);
                }
                continue;
            }
            if !meta.is_file() || meta.len() > MAX_FILE_BYTES {
                continue;
            }
            out.push(path);
            if out.len() >= MAX_SEARCH_FILES {
                return;
            }
        }
    }
}

fn write_file(ctx: &ToolContext, args: &serde_json::Value) -> ToolOutput {
    let rel = match s(args, "path") {
        Some(p) if !p.trim().is_empty() => p,
        _ => return ToolOutput::failure("write_file", "argumento 'path' obrigatorio"),
    };
    let content = s(args, "content").unwrap_or("");
    let abs = match resolve_in_workspace(ctx.root(), rel) {
        Ok(p) => p,
        Err(e) => return ToolOutput::failure("write_file", e),
    };
    let before = std::fs::read_to_string(&abs).unwrap_or_default();
    let excerpt = diff::preview(rel, &before, content, 2, DIFF_CHARS);
    if let Err(why) = ctx.gate.check_write("write_file", rel, &excerpt) {
        return approval_denied(why);
    }
    if let Some(parent) = abs.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    match std::fs::write(&abs, content) {
        Ok(_) => ToolOutput {
            content: format!("escrito {rel} ({} chars)\n{excerpt}", char_count(content)),
            grants: Vec::new(),
            novelty: true,
            action: true,
            blocked: false,
            approval_denied: false,
            cached: false,
            diff: Some(excerpt),
        },
        Err(e) => ToolOutput::failure("write_file", format!("{rel}: {e}")),
    }
}

/// Teto do diff que acompanha a escrita/edicao (modelo + janela + aprovacao).
const DIFF_CHARS: usize = 4_000;

/// Acao barrada pelo gate de aprovacao (ADR-025): nao mudou o disco, entao **nao**
/// conta como acao para a maratona de leitura.
fn approval_denied(why: String) -> ToolOutput {
    ToolOutput {
        content: why,
        approval_denied: true,
        ..Default::default()
    }
}

fn edit_file(ctx: &ToolContext, args: &serde_json::Value) -> ToolOutput {
    let rel = match s(args, "path") {
        Some(p) if !p.trim().is_empty() => p,
        _ => return ToolOutput::failure("edit_file", "argumento 'path' obrigatorio"),
    };
    let old = match s(args, "old_text") {
        Some(t) if !t.is_empty() => t,
        _ => return ToolOutput::failure("edit_file", "argumento 'old_text' obrigatorio"),
    };
    let new = s(args, "new_text").unwrap_or("");
    let abs = match resolve_in_workspace(ctx.root(), rel) {
        Ok(p) => p,
        Err(e) => return ToolOutput::failure("edit_file", e),
    };
    let body = match std::fs::read_to_string(&abs) {
        Ok(c) => c,
        Err(e) => return ToolOutput::failure("edit_file", format!("{rel}: {e}")),
    };
    let hits = body.matches(old).count();
    if hits == 0 {
        return ToolOutput::failure("edit_file", format!("old_text nao encontrado em {rel}"));
    }
    if hits > 1 {
        return ToolOutput::failure(
            "edit_file",
            format!("old_text aparece {hits}x em {rel}; inclua mais contexto para ser unico"),
        );
    }
    let updated = body.replacen(old, new, 1);
    let excerpt = diff::preview(rel, &body, &updated, 2, DIFF_CHARS);
    if let Err(why) = ctx.gate.check_write("edit_file", rel, &excerpt) {
        return approval_denied(why);
    }
    match std::fs::write(&abs, updated) {
        Ok(_) => ToolOutput {
            content: format!("editado {rel} (1 substituicao)\n{excerpt}"),
            grants: Vec::new(),
            novelty: true,
            action: true,
            blocked: false,
            approval_denied: false,
            cached: false,
            diff: Some(excerpt),
        },
        Err(e) => ToolOutput::failure("edit_file", format!("{rel}: {e}")),
    }
}

fn run_command(ctx: &ToolContext, args: &serde_json::Value) -> ToolOutput {
    let command = match s(args, "command") {
        Some(c) if !c.trim().is_empty() => c,
        _ => return ToolOutput::failure("run_command", "argumento 'command' obrigatorio"),
    };
    if let Err(why) = ctx.gate.check_command(command) {
        return approval_denied(why);
    }
    let timeout = u(args, "timeout_ms")
        .map(|v| v as u64)
        .unwrap_or(ctx.cfg.web_timeout_ms);
    let out = match ctx.shell.run(command, ctx.root(), timeout) {
        Ok(o) => o,
        Err(e) => return ToolOutput::failure("run_command", e),
    };
    let mut combined = out.combined();
    if out.timed_out {
        combined.push_str("\n[comando estourou o timeout e foi morto]");
    }
    let spill = spill_output(
        ctx.root(),
        &combined,
        ctx.cfg.shell_output_threshold,
        ctx.cfg.shell_head_lines,
        ctx.cfg.shell_tail_lines,
    );
    let content = format!("exit={}\n{}", out.status, spill.preview);
    ToolOutput {
        content: truncate_chars(&content, ctx.cfg.max_result_chars).to_string(),
        grants: Vec::new(),
        novelty: true,
        action: true,
        blocked: false,
        approval_denied: false,
        cached: false,
        diff: None,
    }
}

fn web_fetch(ctx: &ToolContext, args: &serde_json::Value, cov: &Coverage) -> ToolOutput {
    let raw_url = match s(args, "url") {
        Some(u) if !u.trim().is_empty() => u,
        _ => return ToolOutput::failure("web_fetch", "argumento 'url' obrigatorio"),
    };
    if !ctx.cfg.web_enabled {
        return ToolOutput::failure("web_fetch", "web desligado (REX_WEB=off)");
    }
    let key = web_key(&normalize_url(raw_url));
    if cov.is_complete(&key) {
        return ToolOutput::blocked(format!(
            "LEITURA BLOQUEADA: {key} ja entregue por inteiro ao contexto; use focus/trecho se precisar rever"
        ));
    }
    let url = match validate_url(raw_url, ctx.cfg.allow_private_hosts) {
        Ok(u) => u,
        Err(e) => return ToolOutput::failure("web_fetch", e),
    };
    let req = FetchRequest {
        url: url.clone(),
        timeout_ms: ctx.cfg.web_timeout_ms,
        max_bytes: ctx.cfg.web_max_bytes,
    };
    let resp = match ctx.fetcher.fetch(&req) {
        Ok(r) => r,
        Err(e) => return ToolOutput::failure("web_fetch", e),
    };
    let html = decode_charset(&resp.body, &resp.content_type);
    let base = if resp.final_url.is_empty() {
        url.clone()
    } else {
        resp.final_url.clone()
    };
    let doc = extract(&html, &base);
    let blocks = to_blocks(&doc.text);
    if blocks.is_empty() {
        return ToolOutput::text(format!(
            "{raw_url}: pagina sem texto util (html={} chars)",
            char_count(&html)
        ));
    }
    let budget = u(args, "max_chars")
        .map(|v| v as usize)
        .unwrap_or(ctx.cfg.web_default_chars);
    let sel = select(&blocks, budget, s(args, "focus"));
    let raw_path = spill_web_raw(ctx.root(), &url, &html);

    let mut content = format!(
        "[web_fetch] url={raw_url}\nblocos={} entregues={} (html bruto: {raw_path})\n",
        sel.total, sel.delivered
    );
    content.push_str(&format_for_llm(&doc.title, &sel, budget));
    if !doc.links.is_empty() {
        let links: Vec<String> = doc
            .links
            .iter()
            .take(8)
            .map(|l| format!("- {} -> {}", l.text, l.href))
            .collect();
        content.push_str(&format!(
            "\nLINKS ENCONTRADOS ({})\n{}\n",
            doc.links.len(),
            links.join("\n")
        ));
    }
    let grants = vec![Grant {
        key,
        from: 1,
        to: sel.delivered as u32,
        total: sel.total as u32,
    }];
    ToolOutput {
        content: truncate_chars(&content, ctx.cfg.max_result_chars).to_string(),
        grants,
        novelty: true,
        action: false,
        blocked: false,
        approval_denied: false,
        cached: false,
        diff: None,
    }
}

// O `batch` (ondas + paralelismo) vive em `crate::batch` (ADR-015).
