//! Shell persistente: um interpretador de longa vida reaproveitado entre comandos
//! (F7.4, ADR-017).
//!
//! `StdShell` paga um *spawn* por comando — no Windows sao dezenas de milissegundos cada
//! vez, e um turno com 10 `run_command` gasta tempo criando `cmd.exe` dez vezes. Aqui o
//! processo nasce uma vez e recebe linhas pelo `stdin`; todo comando termina com um echo de
//! sentinela (`__REX_END__<n>:<exit>`) e o leitor devolve o texto ate ela.
//!
//! Regras:
//! - **Timeout por comando**: estourou, o processo e morto e recriado no comando seguinte —
//!   nao fica comando pendurado na sessao.
//! - **cwd reinjetado** em todo comando: o `cd` do modelo nao vaza para a volta seguinte.
//!   Ja o ambiente (`set`/`export`) sobrevive — e o ganho de ser persistente.
//! - **Degradacao**: se o interpretador nao subir, cai para `StdShell` e memoriza; um
//!   `run_command` nunca fica sem shell.
//! - **Delayed expansion** (`/V:ON`) no Windows: e o unico jeito de ler `!ERRORLEVEL!` do
//!   comando recem-executado (com `%ERRORLEVEL%` o valor seria expandido no *parse* da
//!   linha, antes da execucao). Efeito colateral: `!` literal no comando precisa de `^!`;
//!   por isso `StdShell` continua disponivel (`REX_PERSISTENT_SHELL=off`).

use std::io::{BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use rex_core::{RexError, RexResult, ShellOutput, ShellRunner};

use crate::shell::StdShell;

/// Marca que fecha cada comando no stream do interpretador.
const MARK: &str = "__REX_END__";

/// Teto de captura por comando (o *spill* de `tools.rs` corta bem antes disso).
const MAX_CAPTURE: usize = 256 * 1024;

/// Interpretador de longa vida (`cmd /K` no Windows, `sh` no resto).
pub struct PersistentShell {
    state: Mutex<Inner>,
    seq: AtomicU64,
    spawns: AtomicUsize,
}

struct Inner {
    session: Option<Session>,
    /// O interpretador nao subiu: usa `StdShell` e nao tenta mais.
    degraded: bool,
}

struct Session {
    child: Child,
    stdin: ChildStdin,
    rx: Receiver<Vec<u8>>,
}

impl PersistentShell {
    pub fn new() -> Self {
        Self {
            state: Mutex::new(Inner {
                session: None,
                degraded: false,
            }),
            seq: AtomicU64::new(0),
            spawns: AtomicUsize::new(0),
        }
    }

    /// Quantos interpretadores foram criados (1 = sessao reaproveitada o tempo todo).
    pub fn spawns(&self) -> usize {
        self.spawns.load(Ordering::SeqCst)
    }
}

impl Default for PersistentShell {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for PersistentShell {
    fn drop(&mut self) {
        if let Ok(mut inner) = self.state.lock() {
            kill(&mut inner.session);
        }
    }
}

impl ShellRunner for PersistentShell {
    fn run(&self, command: &str, cwd: &Path, timeout_ms: u64) -> RexResult<ShellOutput> {
        let mut inner = self
            .state
            .lock()
            .map_err(|_| RexError::Tool("shell persistente envenenado".to_string()))?;
        if inner.degraded {
            drop(inner);
            return StdShell.run(command, cwd, timeout_ms);
        }

        // Duas tentativas: se o interpretador tiver morrido entre comandos, a escrita no
        // stdin falha e a segunda tentativa ja usa uma sessao nova.
        for attempt in 0..2 {
            if inner.session.is_none() {
                match spawn_session(cwd) {
                    Ok(s) => {
                        self.spawns.fetch_add(1, Ordering::SeqCst);
                        inner.session = Some(s);
                    }
                    Err(_) => {
                        inner.degraded = true;
                        drop(inner);
                        return StdShell.run(command, cwd, timeout_ms);
                    }
                }
            }

            let n = self.seq.fetch_add(1, Ordering::SeqCst);
            let marker = format!("{MARK}{n}:");
            let line = wrap(command, cwd, n);

            let send = match inner.session.as_mut() {
                Some(s) => s.write_line(&line),
                None => Err(RexError::Tool("sessao ausente".to_string())),
            };
            if let Err(e) = send {
                kill(&mut inner.session);
                if attempt == 0 {
                    continue;
                }
                return Err(e);
            }

            let (res, alive) = match inner.session.as_mut() {
                Some(s) => read_until_marker(s, &marker, timeout_ms),
                None => (Err(RexError::Tool("sessao ausente".to_string())), false),
            };
            if !alive {
                kill(&mut inner.session);
            }
            return res;
        }
        Err(RexError::Tool(
            "shell persistente nao respondeu".to_string(),
        ))
    }
}

impl Session {
    fn write_line(&mut self, line: &str) -> RexResult<()> {
        let err = |e: std::io::Error| RexError::Tool(format!("stdin do shell: {e}"));
        self.stdin.write_all(line.as_bytes()).map_err(err)?;
        self.stdin.write_all(b"\n").map_err(err)?;
        self.stdin.flush().map_err(err)?;
        Ok(())
    }
}

/// Linha enviada ao interpretador: `cd` para o cwd do comando + o comando + echo da
/// sentinela com o codigo de saida.
fn wrap(command: &str, cwd: &Path, n: u64) -> String {
    let dir = cwd.display().to_string();
    if cfg!(target_os = "windows") {
        format!("cd /d \"{dir}\" >nul & {command} 2>&1 & echo. & echo {MARK}{n}:!ERRORLEVEL!")
    } else {
        let dir = dir.replace('\'', "'\\''");
        format!(
            "cd '{dir}' >/dev/null 2>&1 ; {{ {command} ; }} 2>&1 ; __rex_rc=$? ; echo ; \
             echo {MARK}{n}:$__rex_rc"
        )
    }
}

fn spawn_session(cwd: &Path) -> RexResult<Session> {
    let mut cmd = if cfg!(target_os = "windows") {
        let mut c = Command::new("cmd");
        c.args(["/Q", "/V:ON", "/K"]);
        c
    } else {
        let mut c = Command::new("sh");
        c.arg("-s");
        c
    };
    if cfg!(target_os = "windows") {
        // O prompt do `cmd` sai no stdout a cada linha lida: com stdin em pipe ele nao
        // aparece na tela, mas vaza no texto capturado (`C:\dir>`). `PROMPT` com um espaco
        // resolve sem tocar no comando.
        cmd.env("PROMPT", " ");
    }
    cmd.current_dir(cwd)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());

    let mut child = cmd
        .spawn()
        .map_err(|e| RexError::Tool(format!("spawn do shell: {e}")))?;
    let stdin = child
        .stdin
        .take()
        .ok_or_else(|| RexError::Tool("shell sem stdin".to_string()))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| RexError::Tool("shell sem stdout".to_string()))?;

    let (tx, rx) = mpsc::channel::<Vec<u8>>();
    std::thread::Builder::new()
        .name("rex-shell-read".to_string())
        .spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut buf = Vec::new();
            loop {
                buf.clear();
                match reader.read_until(b'\n', &mut buf) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {
                        if tx.send(buf.clone()).is_err() {
                            break;
                        }
                    }
                }
            }
        })
        .map_err(|e| RexError::Tool(format!("thread do shell: {e}")))?;

    Ok(Session { child, stdin, rx })
}

/// Le linhas ate a sentinela. Devolve a saida e se a sessao continua viva.
fn read_until_marker(
    session: &mut Session,
    marker: &str,
    timeout_ms: u64,
) -> (RexResult<ShellOutput>, bool) {
    let deadline = Instant::now() + Duration::from_millis(timeout_ms.max(1));
    let mut out = String::new();
    let mut truncated = false;

    loop {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            let _ = session.child.kill();
            let _ = session.child.wait();
            return (
                Ok(ShellOutput {
                    status: -1,
                    stdout: out,
                    stderr: String::new(),
                    timed_out: true,
                }),
                false,
            );
        }
        match session.rx.recv_timeout(remaining) {
            Ok(raw) => {
                let text = String::from_utf8_lossy(&raw).to_string();
                let trimmed = text.trim_end_matches(['\r', '\n']);
                if let Some(pos) = trimmed.find(marker) {
                    push_line(&mut out, &trimmed[..pos], &mut truncated);
                    let code = trimmed[pos + marker.len()..]
                        .trim()
                        .parse::<i32>()
                        .unwrap_or(-1);
                    return (
                        Ok(ShellOutput {
                            status: code,
                            stdout: out,
                            stderr: String::new(),
                            timed_out: false,
                        }),
                        true,
                    );
                }
                push_line(&mut out, trimmed, &mut truncated);
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => {
                return (
                    Ok(ShellOutput {
                        status: -1,
                        stdout: out,
                        stderr: "interpretador encerrou".to_string(),
                        timed_out: false,
                    }),
                    false,
                );
            }
        }
    }
}

fn push_line(out: &mut String, line: &str, truncated: &mut bool) {
    if *truncated {
        return;
    }
    if out.len() + line.len() > MAX_CAPTURE {
        out.push_str("\n[saida do shell cortada]");
        *truncated = true;
        return;
    }
    out.push_str(line);
    out.push('\n');
}

fn kill(session: &mut Option<Session>) {
    if let Some(mut s) = session.take() {
        let _ = s.child.kill();
        let _ = s.child.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn cwd() -> PathBuf {
        std::env::current_dir().expect("cwd")
    }

    #[test]
    fn reaproveita_o_mesmo_processo_entre_comandos() {
        let sh = PersistentShell::new();
        let a = sh.run("echo um", &cwd(), 5000).unwrap();
        let b = sh.run("echo dois", &cwd(), 5000).unwrap();
        assert!(a.stdout.contains("um"), "{a:?}");
        assert!(b.stdout.contains("dois"), "{b:?}");
        assert!(!a.stdout.contains(MARK), "sentinela vazou: {:?}", a.stdout);
        assert_eq!(sh.spawns(), 1, "um interpretador para os dois comandos");
    }

    #[test]
    fn devolve_o_codigo_de_saida_do_comando() {
        let sh = PersistentShell::new();
        let ok = sh.run("echo ok", &cwd(), 5000).unwrap();
        assert_eq!(ok.status, 0, "{ok:?}");
        let failing = if cfg!(target_os = "windows") {
            "cmd /c exit 3"
        } else {
            "sh -c 'exit 3'"
        };
        let bad = sh.run(failing, &cwd(), 5000).unwrap();
        assert_eq!(bad.status, 3, "{bad:?}");
        assert!(!bad.timed_out);
    }

    #[test]
    fn comando_inexistente_nao_derruba_a_sessao() {
        let sh = PersistentShell::new();
        let bad = sh.run("rex_comando_que_nao_existe", &cwd(), 5000).unwrap();
        assert_ne!(bad.status, 0, "{bad:?}");
        let ok = sh.run("echo depois", &cwd(), 5000).unwrap();
        assert!(ok.stdout.contains("depois"), "{ok:?}");
        assert_eq!(sh.spawns(), 1, "a sessao sobreviveu ao erro");
    }

    #[test]
    fn estado_do_interpretador_sobrevive_entre_comandos() {
        let sh = PersistentShell::new();
        if cfg!(target_os = "windows") {
            sh.run("set REX_SHELL_TESTE=persistiu", &cwd(), 5000)
                .unwrap();
            let out = sh.run("echo %REX_SHELL_TESTE%", &cwd(), 5000).unwrap();
            assert!(out.stdout.contains("persistiu"), "{out:?}");
        } else {
            sh.run("export REX_SHELL_TESTE=persistiu", &cwd(), 5000)
                .unwrap();
            let out = sh.run("echo $REX_SHELL_TESTE", &cwd(), 5000).unwrap();
            assert!(out.stdout.contains("persistiu"), "{out:?}");
        }
        assert_eq!(sh.spawns(), 1);
    }

    #[test]
    fn respeita_o_cwd_de_cada_comando() {
        let dir = std::env::temp_dir().join(format!("rex_shell_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let sh = PersistentShell::new();
        let cmd = if cfg!(target_os = "windows") {
            "cd"
        } else {
            "pwd"
        };
        let out = sh.run(cmd, &dir, 5000).unwrap();
        let needle = format!("rex_shell_{}", std::process::id());
        assert!(out.stdout.to_lowercase().contains(&needle), "{out:?}");
        // E o cwd nao vaza: o comando seguinte em outro diretorio ve o diretorio dele.
        let here = sh.run(cmd, &cwd(), 5000).unwrap();
        assert!(!here.stdout.to_lowercase().contains(&needle), "{here:?}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn timeout_mata_o_processo_e_o_proximo_comando_funciona() {
        let sh = PersistentShell::new();
        let slow = if cfg!(target_os = "windows") {
            "ping -n 6 127.0.0.1 >nul"
        } else {
            "sleep 6"
        };
        let out = sh.run(slow, &cwd(), 300).unwrap();
        assert!(out.timed_out, "{out:?}");
        let after = sh.run("echo vivo", &cwd(), 5000).unwrap();
        assert!(after.stdout.contains("vivo"), "{after:?}");
        assert_eq!(after.status, 0);
        assert_eq!(
            sh.spawns(),
            2,
            "processo morto no timeout e recriado depois"
        );
    }
}
