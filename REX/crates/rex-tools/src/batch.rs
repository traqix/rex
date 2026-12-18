//! `batch` com dependencias e fan-out paralelo (ADR-015).
//!
//! O modelo manda `calls` com `id`/`depends_on`. Chamadas independentes rodam em
//! paralelo (mesma "onda"); quem depende de outra espera a onda da dependencia.
//! Erro de dependencia (id desconhecido, ciclo, `batch` aninhado) vira **texto** na
//! propria chamada - nunca `Err` nem `panic` (ADR-011).

use std::collections::BTreeMap;

use rex_core::text::truncate_chars;
use rex_readstate::coverage::Coverage;

use crate::registry::{ToolContext, ToolOutput};
use crate::tools::dispatch;

/// Teto de chamadas simultaneas por onda.
const MAX_PARALLEL: usize = 4;

/// Ferramentas que nao mudam o disco: podem rodar em paralelo na mesma onda.
const PARALLEL_SAFE: [&str; 6] = [
    "list_files",
    "read_file",
    "read_files",
    "search_text",
    "run_command",
    "web_fetch",
];

struct Item {
    index: usize,
    id: String,
    tool: String,
    args: serde_json::Value,
    deps: Vec<String>,
}

/// Plano de execucao: ondas (indices na ordem original) + erros por chamada.
struct Plan {
    waves: Vec<Vec<usize>>,
    errors: BTreeMap<usize, String>,
}

/// Le `calls` sem confiar no formato: campo faltando vira string vazia/lista vazia.
fn parse(calls: &[serde_json::Value]) -> Vec<Item> {
    calls
        .iter()
        .enumerate()
        .map(|(index, call)| {
            let id = call
                .get("id")
                .and_then(|v| v.as_str())
                .filter(|s| !s.is_empty())
                .map(|s| s.to_string())
                .unwrap_or_else(|| index.to_string());
            let tool = call
                .get("tool")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let args = call.get("args").cloned().unwrap_or(serde_json::json!({}));
            let deps = call
                .get("depends_on")
                .and_then(|v| v.as_array())
                .map(|a| {
                    a.iter()
                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_default();
            Item {
                index,
                id,
                tool,
                args,
                deps,
            }
        })
        .collect()
}

/// Agrupa as chamadas em ondas: onda 0 = sem dependencia; onda N = 1 + maior onda
/// das dependencias. Chamadas com erro de plano ficam fora das ondas.
fn plan_waves(items: &[Item]) -> Plan {
    let mut errors: BTreeMap<usize, String> = BTreeMap::new();
    let mut id_of: BTreeMap<&str, usize> = BTreeMap::new();

    for it in items {
        if let Some(prev) = id_of.insert(it.id.as_str(), it.index) {
            errors
                .entry(prev)
                .or_insert_with(|| format!("id '{}' repetido no batch", it.id));
            errors
                .entry(it.index)
                .or_insert_with(|| format!("id '{}' repetido no batch", it.id));
        }
    }
    for it in items {
        if it.tool == "batch" {
            errors
                .entry(it.index)
                .or_insert_with(|| "batch aninhado recusado".to_string());
        }
        for d in &it.deps {
            if !id_of.contains_key(d.as_str()) {
                errors
                    .entry(it.index)
                    .or_insert_with(|| format!("depends_on aponta para id desconhecido: '{d}'"));
            }
        }
    }

    let mut level: Vec<Option<usize>> = vec![None; items.len()];
    let mut state = vec![0u8; items.len()]; // 0 = novo, 1 = visitando, 2 = pronto
    for i in 0..items.len() {
        wave_of(i, items, &id_of, &mut state, &mut level, &mut errors);
    }

    let mut waves: Vec<Vec<usize>> = Vec::new();
    for (i, l) in level.iter().enumerate() {
        let Some(l) = *l else { continue };
        if errors.contains_key(&i) {
            continue;
        }
        while waves.len() <= l {
            waves.push(Vec::new());
        }
        waves[l].push(i);
    }
    Plan { waves, errors }
}

/// Onda de uma chamada (recursivo). Devolve `None` se ela (ou uma dependencia) tem erro.
fn wave_of(
    i: usize,
    items: &[Item],
    id_of: &BTreeMap<&str, usize>,
    state: &mut Vec<u8>,
    level: &mut Vec<Option<usize>>,
    errors: &mut BTreeMap<usize, String>,
) -> Option<usize> {
    if errors.contains_key(&i) {
        state[i] = 2;
        return None;
    }
    if let Some(l) = level[i] {
        return Some(l);
    }
    if state[i] == 1 {
        errors
            .entry(i)
            .or_insert_with(|| format!("ciclo em depends_on envolvendo '{}'", items[i].id));
        return None;
    }
    state[i] = 1;
    let mut best = 0usize;
    for d in &items[i].deps {
        let Some(&j) = id_of.get(d.as_str()) else {
            continue;
        };
        if j == i {
            errors
                .entry(i)
                .or_insert_with(|| format!("'{}' depende de si mesma", items[i].id));
            state[i] = 2;
            return None;
        }
        match wave_of(j, items, id_of, state, level, errors) {
            Some(l) => best = best.max(l + 1),
            None => {
                errors
                    .entry(i)
                    .or_insert_with(|| format!("depende de '{d}', que nao sera executada"));
                state[i] = 2;
                return None;
            }
        }
    }
    state[i] = 2;
    level[i] = Some(best);
    Some(best)
}

/// Uma chamada sozinha e segura para paralelizar?
fn parallel_safe(tool: &str) -> bool {
    PARALLEL_SAFE.contains(&tool)
}

/// Executa a onda em threads (lotes de `MAX_PARALLEL`), devolvendo na ordem original.
fn run_parallel(
    ctx: &ToolContext,
    cov: &Coverage,
    items: &[Item],
    wave: &[usize],
) -> Vec<(usize, ToolOutput)> {
    let mut out: Vec<(usize, ToolOutput)> = Vec::new();
    for chunk in wave.chunks(MAX_PARALLEL) {
        let collected = std::sync::Mutex::new(Vec::<(usize, ToolOutput)>::new());
        std::thread::scope(|s| {
            for &i in chunk {
                let item = &items[i];
                let sink = &collected;
                s.spawn(move || {
                    let res = dispatch(ctx, &item.tool, &item.args, cov);
                    if let Ok(mut g) = sink.lock() {
                        g.push((i, res));
                    }
                });
            }
        });
        out.extend(collected.into_inner().unwrap_or_default());
    }
    out.sort_by_key(|(i, _)| *i);
    out
}

/// Ponto de entrada do `batch`: planeja ondas, executa (paralelo quando seguro) e
/// devolve tudo no formato `--- [i] tool ---`, na ordem em que o modelo pediu.
pub fn run(ctx: &ToolContext, args: &serde_json::Value, cov: &Coverage) -> ToolOutput {
    let calls = args
        .get("calls")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    if calls.is_empty() {
        return ToolOutput::failure("batch", "argumento 'calls' obrigatorio (lista nao vazia)");
    }
    let items = parse(&calls);
    let plan = plan_waves(&items);

    let mut results: Vec<Option<ToolOutput>> = vec![None; items.len()];
    for (i, why) in &plan.errors {
        results[*i] = Some(ToolOutput::failure(&items[*i].tool, why));
    }

    let mut summary: Vec<String> = Vec::new();
    for (w, wave) in plan.waves.iter().enumerate() {
        let parallel = wave.len() > 1 && wave.iter().all(|i| parallel_safe(&items[*i].tool));
        if parallel {
            summary.push(format!("onda {w}: {} em paralelo", wave.len()));
            for (i, res) in run_parallel(ctx, cov, &items, wave) {
                results[i] = Some(res);
            }
        } else {
            summary.push(format!("onda {w}: {} sequencial", wave.len()));
            for &i in wave {
                results[i] = Some(dispatch(ctx, &items[i].tool, &items[i].args, cov));
            }
        }
    }

    let mut out = format!(
        "[batch] {} chamada(s), {} onda(s): {}\n",
        items.len(),
        plan.waves.len(),
        if summary.is_empty() {
            "nenhuma execucao".to_string()
        } else {
            summary.join("; ")
        }
    );
    let mut grants = Vec::new();
    let mut novelty = false;
    let mut action = false;
    let mut denied = false;
    let mut diffs: Vec<String> = Vec::new();
    for (i, item) in items.iter().enumerate() {
        let res = results[i]
            .take()
            .unwrap_or_else(|| ToolOutput::failure(&item.tool, "nao executada"));
        out.push_str(&format!("--- [{i}] {} ---\n{}\n\n", item.tool, res.content));
        grants.extend(res.grants);
        novelty |= res.novelty;
        action |= res.action;
        denied |= res.approval_denied;
        if let Some(d) = res.diff {
            diffs.push(d);
        }
    }
    ToolOutput {
        content: truncate_chars(&out, ctx.cfg.max_result_chars).to_string(),
        grants,
        novelty,
        action,
        blocked: false,
        approval_denied: denied,
        cached: false,
        diff: if diffs.is_empty() {
            None
        } else {
            Some(diffs.join("\n"))
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::{Path, PathBuf};
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;
    use std::time::Duration;

    use rex_core::{RexConfig, RexResult, ShellOutput, ShellRunner};

    fn ws(nome: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-batch-{nome}"));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    /// Shell que mede quantas chamadas ficam em voo ao mesmo tempo.
    struct SlowShell {
        cur: AtomicUsize,
        max: AtomicUsize,
        calls: AtomicUsize,
    }

    impl SlowShell {
        fn new() -> Self {
            Self {
                cur: AtomicUsize::new(0),
                max: AtomicUsize::new(0),
                calls: AtomicUsize::new(0),
            }
        }
    }

    impl ShellRunner for SlowShell {
        fn run(&self, _c: &str, _cwd: &Path, _t: u64) -> RexResult<ShellOutput> {
            let now = self.cur.fetch_add(1, Ordering::SeqCst) + 1;
            self.max.fetch_max(now, Ordering::SeqCst);
            std::thread::sleep(Duration::from_millis(120));
            self.cur.fetch_sub(1, Ordering::SeqCst);
            self.calls.fetch_add(1, Ordering::SeqCst);
            Ok(ShellOutput {
                status: 0,
                stdout: "ok".to_string(),
                ..Default::default()
            })
        }
    }

    fn ctx_com(dir: &Path, shell: Arc<dyn ShellRunner>) -> ToolContext {
        let cfg = RexConfig::new(dir);
        ToolContext::new(cfg, rex_web::default_fetcher(), shell)
    }

    fn chamadas(v: serde_json::Value) -> serde_json::Value {
        serde_json::json!({ "calls": v })
    }

    #[test]
    fn ondas_por_dependencia() {
        let items = parse(&[
            serde_json::json!({"id": "a", "tool": "list_files"}),
            serde_json::json!({"id": "b", "tool": "list_files", "depends_on": ["a"]}),
            serde_json::json!({"id": "c", "tool": "list_files", "depends_on": ["b"]}),
            serde_json::json!({"id": "d", "tool": "list_files"}),
        ]);
        let plan = plan_waves(&items);
        assert!(plan.errors.is_empty(), "{:?}", plan.errors);
        assert_eq!(plan.waves, vec![vec![0, 3], vec![1], vec![2]]);
    }

    #[test]
    fn id_desconhecido_vira_erro_e_nao_executa() {
        let dir = ws("unknown");
        let shell = Arc::new(SlowShell::new());
        let ctx = ctx_com(&dir, shell.clone());
        let cov = Coverage::new();
        let args = chamadas(serde_json::json!([
            {"tool": "run_command", "args": {"command": "x"}, "depends_on": ["nao_existe"]}
        ]));
        let out = run(&ctx, &args, &cov);
        assert!(
            out.content.contains("id desconhecido: 'nao_existe'"),
            "{}",
            out.content
        );
        assert_eq!(
            shell.calls.load(Ordering::SeqCst),
            0,
            "nao podia ter rodado"
        );
    }

    #[test]
    fn ciclo_e_detectado_sem_executar() {
        let dir = ws("cycle");
        let shell = Arc::new(SlowShell::new());
        let ctx = ctx_com(&dir, shell.clone());
        let cov = Coverage::new();
        let args = chamadas(serde_json::json!([
            {"id": "a", "tool": "run_command", "args": {"command": "x"}, "depends_on": ["b"]},
            {"id": "b", "tool": "run_command", "args": {"command": "y"}, "depends_on": ["a"]}
        ]));
        let out = run(&ctx, &args, &cov);
        assert!(out.content.contains("ciclo"), "{}", out.content);
        assert_eq!(shell.calls.load(Ordering::SeqCst), 0);
    }

    #[test]
    fn independentes_rodam_na_mesma_onda_em_paralelo() {
        let dir = ws("parallel");
        let shell = Arc::new(SlowShell::new());
        let ctx = ctx_com(&dir, shell.clone());
        let cov = Coverage::new();
        let args = chamadas(serde_json::json!([
            {"tool": "run_command", "args": {"command": "a"}},
            {"tool": "run_command", "args": {"command": "b"}},
            {"tool": "run_command", "args": {"command": "c"}}
        ]));
        let out = run(&ctx, &args, &cov);
        assert!(out.content.contains("1 onda(s)"), "{}", out.content);
        assert!(out.content.contains("3 em paralelo"), "{}", out.content);
        assert_eq!(shell.calls.load(Ordering::SeqCst), 3);
        assert!(
            shell.max.load(Ordering::SeqCst) >= 2,
            "as chamadas nao rodaram em paralelo (max concorrente = {})",
            shell.max.load(Ordering::SeqCst)
        );
        // ordem de saida preservada mesmo com execucao concorrente
        let i0 = out.content.find("--- [0]").unwrap();
        let i2 = out.content.find("--- [2]").unwrap();
        assert!(i0 < i2, "{}", out.content);
    }

    #[test]
    fn dependente_espera_e_ve_o_que_a_anterior_escreveu() {
        let dir = ws("dep-chain");
        let ctx = ctx_com(&dir, Arc::new(SlowShell::new()));
        let cov = Coverage::new();
        let args = chamadas(serde_json::json!([
            {"id": "w", "tool": "write_file", "args": {"path": "notas.md", "content": "linha um\nlinha dois\n"}},
            {"id": "r", "tool": "read_file", "args": {"path": "notas.md"}, "depends_on": ["w"]}
        ]));
        let out = run(&ctx, &args, &cov);
        assert!(out.content.contains("2 onda(s)"), "{}", out.content);
        assert!(
            out.content.contains("linha dois"),
            "o read nao viu o arquivo: {}",
            out.content
        );
        assert!(dir.join("notas.md").is_file());
    }

    #[test]
    fn escrita_na_mesma_onda_fica_sequencial() {
        let dir = ws("write-seq");
        let ctx = ctx_com(&dir, Arc::new(SlowShell::new()));
        let cov = Coverage::new();
        let args = chamadas(serde_json::json!([
            {"tool": "write_file", "args": {"path": "a.txt", "content": "1"}},
            {"tool": "write_file", "args": {"path": "b.txt", "content": "2"}}
        ]));
        let out = run(&ctx, &args, &cov);
        assert!(out.content.contains("2 sequencial"), "{}", out.content);
        assert!(dir.join("a.txt").is_file() && dir.join("b.txt").is_file());
    }

    #[test]
    fn batch_aninhado_e_recusado() {
        let dir = ws("nested");
        let ctx = ctx_com(&dir, Arc::new(SlowShell::new()));
        let cov = Coverage::new();
        let args = chamadas(serde_json::json!([
            {"tool": "batch", "args": {"calls": [{"tool": "list_files"}]}}
        ]));
        let out = run(&ctx, &args, &cov);
        assert!(
            out.content.contains("batch aninhado recusado"),
            "{}",
            out.content
        );
    }

    #[test]
    fn batch_vazio_falha_com_texto() {
        let dir = ws("empty");
        let ctx = ctx_com(&dir, Arc::new(SlowShell::new()));
        let out = run(&ctx, &serde_json::json!({"calls": []}), &Coverage::new());
        assert!(out.content.contains("calls"), "{}", out.content);
    }
}
