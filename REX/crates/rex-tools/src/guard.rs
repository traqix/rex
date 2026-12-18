//! Classificacao de risco de comando (F7.12).
//!
//! O chassi nao pede ao modelo para "ter cuidado": ele decide, local e deterministico,
//! quais comandos precisam de aprovacao humana antes de tocar no disco.
//!
//! Regras:
//! - Tokeniza em minusculas **descartando o conteudo entre aspas** (uma string com
//!   `rm -rf` dentro nao e um `rm`).
//! - So examina o **primeiro token de cada segmento** (`;`, `&&`, `||`, `|`, `&`):
//!   `echo rm -rf x` nao e destrutivo, `rm -rf x` e.
//! - Falso positivo e aceitavel (pede aprovacao a mais); falso negativo nao e.

/// Veredito de um comando.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Risk {
    /// Pode rodar direto.
    Safe,
    /// Precisa de aprovacao humana (motivo legivel).
    Destructive(String),
}

impl Risk {
    pub fn is_destructive(&self) -> bool {
        matches!(self, Risk::Destructive(_))
    }

    pub fn motive(&self) -> Option<&str> {
        match self {
            Risk::Destructive(m) => Some(m.as_str()),
            Risk::Safe => None,
        }
    }
}

/// Separadores de comando: viram tokens proprios para marcar inicio de segmento.
const SEPS: [&str; 5] = ["&&", "||", ";", "|", "&"];

/// Tokeniza em minusculas, sem o conteudo das strings entre aspas, mantendo os
/// separadores como tokens proprios (`"a && b"` -> `["a", "&&", "b"]`).
pub fn tokens(cmd: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut quote: Option<char> = None;
    let chars: Vec<char> = cmd.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        let ch = chars[i];
        match quote {
            Some(q) => {
                if ch == q {
                    quote = None;
                }
                // string descartada: `"rm -rf /"` nao e um comando
            }
            None => {
                if ch == '\'' || ch == '"' {
                    quote = Some(ch);
                    i += 1;
                    continue;
                }
                let next = chars.get(i + 1).copied();
                let two: Option<String> = next.map(|n| format!("{ch}{n}").to_ascii_lowercase());
                if let Some(par) = &two {
                    if par == "&&" || par == "||" {
                        if !cur.is_empty() {
                            out.push(std::mem::take(&mut cur));
                        }
                        out.push(par.clone());
                        i += 2;
                        continue;
                    }
                }
                if ch.is_whitespace() || ";|&()<>".contains(ch) {
                    if !cur.is_empty() {
                        out.push(std::mem::take(&mut cur));
                    }
                    if ";|&".contains(ch) {
                        out.push(ch.to_string());
                    }
                } else {
                    cur.push(ch.to_ascii_lowercase());
                }
            }
        }
        i += 1;
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

/// Segmento atual: tokens ate o proximo separador.
fn segment(toks: &[String]) -> &[String] {
    let end = toks
        .iter()
        .position(|t| SEPS.contains(&t.as_str()))
        .unwrap_or(toks.len());
    &toks[..end]
}

/// Verifica um segmento (um comando) e devolve o motivo quando e destrutivo.
fn check_segment(seg: &[String]) -> Option<String> {
    let verb = seg.first()?.as_str();
    let args: Vec<&str> = seg[1..].iter().map(|s| s.as_str()).collect();
    let has = |f: &str| args.iter().any(|x| *x == f);
    let any_starts = |p: &str| args.iter().any(|x| x.starts_with(p));

    match verb {
        "rm" => {
            let recursive = args.iter().any(|f| {
                f.starts_with('-') && !f.starts_with("--") && f.contains('r') || *f == "--recursive"
            });
            let glob = args.iter().any(|t| *t == "~" || t.contains('*'));
            if recursive || glob {
                return Some("rm recursivo/glob".to_string());
            }
            None
        }
        "del" | "erase" => {
            if any_starts("/s") || any_starts("/q") || glob_any(&args) {
                return Some("del recursivo".to_string());
            }
            None
        }
        "rmdir" | "rd" => {
            if any_starts("/s") {
                return Some("rmdir recursivo".to_string());
            }
            None
        }
        "remove-item" => {
            if any_starts("-recurse") || has("-rec") || any_starts("-force") {
                return Some("Remove-Item recursivo/forcado".to_string());
            }
            None
        }
        "format" => Some("format de disco".to_string()),
        "mkfs" => Some("formatacao de filesystem".to_string()),
        "dd" => {
            if any_starts("of=") {
                Some("dd escrevendo em dispositivo".to_string())
            } else {
                None
            }
        }
        "shutdown" | "reboot" | "halt" | "poweroff" => {
            Some("desliga/reinicia a maquina".to_string())
        }
        "git" => check_git(&args),
        "chmod" | "chown" => {
            let recursive = has("-r") || any_starts("--recursive");
            let root_target = args.iter().any(|a| *a == "/" || *a == "/*");
            if recursive && root_target {
                Some(format!("{verb} recursivo na raiz"))
            } else {
                None
            }
        }
        _ => {
            // `drop table` / `drop database` / `truncate table` em SQL solto.
            let joined = seg.join(" ");
            if joined.starts_with("drop ")
                && (joined.contains("table") || joined.contains("database"))
            {
                return Some("DDL destrutivo (DROP)".to_string());
            }
            if joined.starts_with("truncate ") && joined.contains("table") {
                return Some("DDL destrutivo (TRUNCATE)".to_string());
            }
            None
        }
    }
}

fn glob_any(args: &[&str]) -> bool {
    args.iter().any(|t| *t == "*" || t.contains('*'))
}

fn check_git(args: &[&str]) -> Option<String> {
    let sub = args.first().copied().unwrap_or("");
    let rest: Vec<&str> = args.iter().skip(1).copied().collect();
    match sub {
        "reset" => {
            if rest.contains(&"--hard") {
                Some("git reset --hard (descarta alteracoes locais)".to_string())
            } else {
                None
            }
        }
        "clean" => {
            let force = rest
                .iter()
                .any(|f| f.starts_with('-') && !f.starts_with("--") && f.contains('f'));
            if force {
                Some("git clean -f (apaga arquivos nao versionados)".to_string())
            } else {
                None
            }
        }
        "push" => {
            // `--force-with-lease` e mais seguro, nao entra aqui.
            let force = rest.iter().any(|f| *f == "--force" || *f == "-f");
            if force {
                Some("git push --force (reescreve historico remoto)".to_string())
            } else {
                None
            }
        }
        _ => None,
    }
}

/// Classifica o comando inteiro (qualquer segmento destrutivo contamina o total).
pub fn classify(cmd: &str) -> Risk {
    let flat: String = cmd
        .chars()
        .filter(|c| !c.is_whitespace())
        .collect::<String>();
    if flat.contains(":(){:|:&};:") {
        return Risk::Destructive("fork bomb".to_string());
    }
    let toks = tokens(cmd);
    for i in 0..toks.len() {
        let first = i == 0 || SEPS.contains(&toks[i - 1].as_str());
        if !first || SEPS.contains(&toks[i].as_str()) {
            continue;
        }
        if let Some(motive) = check_segment(segment(&toks[i..])) {
            return Risk::Destructive(motive);
        }
    }
    Risk::Safe
}

#[cfg(test)]
mod tests {
    use super::*;

    fn motivo(cmd: &str) -> Option<String> {
        classify(cmd).motive().map(|s| s.to_string())
    }

    #[test]
    fn comando_comum_e_seguro() {
        for c in [
            "cargo test --workspace",
            "echo ola",
            "git status",
            "git push origin main",
            "ls -la",
            "python -m pytest -q",
            "git clean -n",
            "git reset --soft HEAD~1",
            "chmod +x script.sh",
        ] {
            assert_eq!(classify(c), Risk::Safe, "nao devia ser destrutivo: {c}");
        }
    }

    #[test]
    fn rm_recursivo_e_destrutivo() {
        assert!(motivo("rm -rf build").is_some());
        assert!(motivo("rm -fr /tmp/x").is_some());
        assert!(motivo("rm --recursive pasta").is_some());
        assert!(motivo("rm *.log").is_some());
        assert!(
            motivo("rm -f arquivo.txt").is_none(),
            "apagar um arquivo nomeado nao pede"
        );
    }

    #[test]
    fn remove_no_windows_e_destrutivo() {
        assert!(motivo("del /s /q build").is_some());
        assert!(motivo("rmdir /s /q pasta").is_some());
        assert!(motivo("rd /s pasta").is_some());
        assert!(motivo("Remove-Item -Recurse -Force pasta").is_some());
    }

    #[test]
    fn git_que_reescreve_pede_aprovacao() {
        assert!(motivo("git reset --hard origin/main").is_some());
        assert!(motivo("git clean -fd").is_some());
        assert!(motivo("git push --force origin main").is_some());
        assert!(motivo("git push -f").is_some());
        assert!(
            motivo("git push --force-with-lease").is_none(),
            "lease e mais seguro"
        );
    }

    #[test]
    fn segmento_depois_de_separador_conta() {
        assert!(motivo("echo oi && rm -rf x").is_some());
        assert!(motivo("cargo test; git reset --hard").is_some());
        // Mas o primeiro token manda: `echo rm -rf x` nao e um `rm`.
        assert!(motivo("echo rm -rf x").is_none());
    }

    #[test]
    fn string_com_comando_perigoso_nao_conta() {
        assert!(motivo("echo \"rm -rf /\"").is_none());
        assert!(motivo("git commit -m 'git reset --hard'").is_none());
        // E o segmento real depois da string ainda e visto.
        assert!(motivo("echo \"oi\" && rm -rf x").is_some());
    }

    #[test]
    fn desligar_a_maquina_e_destrutivo() {
        assert!(motivo("shutdown /s /t 0").is_some());
        assert!(motivo("reboot").is_some());
    }

    #[test]
    fn fork_bomb_e_reconhecida() {
        assert!(classify(":(){ :|:& };:").is_destructive());
    }

    #[test]
    fn tokens_mantem_separadores_e_removem_aspas() {
        let t = tokens("a \"b c\" && d");
        assert_eq!(t, vec!["a", "&&", "d"]);
    }
}
