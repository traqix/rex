//! Execucao de comando: implementacao real (`StdShell`) e dublê (`FakeShell`).
//!
//! `StdShell` usa `cmd /C` no Windows e `sh -c` no resto; nunca `eval`. Timeout por
//! comando (o processo e morto ao estourar).

use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use rex_core::{RexError, RexResult, ShellOutput, ShellRunner};

/// Runner real por processo filho.
pub struct StdShell;

impl ShellRunner for StdShell {
    fn run(&self, command: &str, cwd: &Path, timeout_ms: u64) -> RexResult<ShellOutput> {
        let mut cmd = if cfg!(target_os = "windows") {
            let mut c = Command::new("cmd");
            c.args(["/C", command]);
            c
        } else {
            let mut c = Command::new("sh");
            c.args(["-c", command]);
            c
        };
        cmd.current_dir(cwd)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let mut child = cmd.spawn().map_err(|e| RexError::Tool(format!("spawn: {e}")))?;
        let deadline = Instant::now() + Duration::from_millis(timeout_ms.max(1));

        loop {
            match child.try_wait() {
                Ok(Some(_)) => break,
                Ok(None) => {
                    if Instant::now() >= deadline {
                        let _ = child.kill();
                        let out = child.wait_with_output().map_err(|e| RexError::Tool(e.to_string()))?;
                        return Ok(ShellOutput {
                            status: -1,
                            stdout: String::from_utf8_lossy(&out.stdout).to_string(),
                            stderr: String::from_utf8_lossy(&out.stderr).to_string(),
                            timed_out: true,
                        });
                    }
                    std::thread::sleep(Duration::from_millis(10));
                }
                Err(e) => return Err(RexError::Tool(format!("wait: {e}"))),
            }
        }
        let out = child.wait_with_output().map_err(|e| RexError::Tool(e.to_string()))?;
        Ok(ShellOutput {
            status: out.status.code().unwrap_or(-1),
            stdout: String::from_utf8_lossy(&out.stdout).to_string(),
            stderr: String::from_utf8_lossy(&out.stderr).to_string(),
            timed_out: false,
        })
    }
}

/// Dublê deterministico para testes: devolve sempre o mesmo texto.
#[derive(Debug, Clone, Default)]
pub struct FakeShell {
    pub stdout: String,
    pub stderr: String,
    pub status: i32,
    pub calls: std::cell::Cell<usize>,
}

impl FakeShell {
    pub fn ok(stdout: impl Into<String>) -> Self {
        Self { stdout: stdout.into(), ..Default::default() }
    }

    pub fn failing(status: i32, stderr: impl Into<String>) -> Self {
        Self { status, stderr: stderr.into(), ..Default::default() }
    }
}

impl ShellRunner for FakeShell {
    fn run(&self, _command: &str, _cwd: &Path, _timeout_ms: u64) -> RexResult<ShellOutput> {
        self.calls.set(self.calls.get() + 1);
        Ok(ShellOutput {
            status: self.status,
            stdout: self.stdout.clone(),
            stderr: self.stderr.clone(),
            timed_out: false,
        })
    }
}
