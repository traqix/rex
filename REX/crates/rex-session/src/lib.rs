//! Historico de sessoes em `.rex/sessions/<id>.jsonl` — ADR-024.
//!
//! Uma linha JSON por evento (`kind`), **append-only**: o arquivo e a auditoria do turno
//! e a fonte da retomada. Duas regras herdadas do resto do chassi:
//!
//! - **Escrita e otimizacao**, como o cache do indice (ADR-018): falha de disco nunca
//!   derruba o turno — quem chama ignora o `io::Result`.
//! - **Retomada e resumo, nao replay**: o texto que volta ao prompt sao os ultimos N
//!   turnos condensados (pedido, resposta, parada, arquivos). Resultado de ferramenta
//!   **nao** volta: o disco mudou desde entao e o harness rele do disco, nao do log
//!   (mesma logica do ADR-021).

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};

/// Diretorio das sessoes, relativo a raiz do workspace (o mesmo `.rex` do cache).
pub const DIR: &str = ".rex/sessions";
/// Formato do `Header`. Incrementar marca arquivos antigos como de outra geracao.
pub const VERSION: u32 = 1;
/// Teto de caracteres de um texto gravado (pedido / resposta).
///
/// Alto de proposito: o `.jsonl` e a fonte do transcript que a janela desenha
/// (ADR-024), nao so da retomada. O resumo continua curto porque corta de novo
/// em `resume_text` (200/300 chars por campo).
pub const MAX_TEXT: usize = 100_000;
/// Turnos anteriores que entram na retomada por padrao.
pub const RESUME_TURNS: usize = 3;
/// Orcamento de caracteres da retomada por padrao.
pub const RESUME_CHARS: usize = 1_200;

/// Uma linha do historico. `kind` e o discriminante injetado pelo serde.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Line {
    Header {
        version: u32,
        id: String,
        created_ms: u64,
        workspace: String,
        model: String,
    },
    /// Inicio de um turno (numeracao 1-based, monotonica dentro da sessao).
    ///
    /// `at_ms` e' o instante (ms desde a epoch) em que o turno comecou: e' o que
    /// deixa a janela agrupar a thread por dia. Arquivos antigos nao tem o campo
    /// (`default` = 0, "sem data") — nunca quebra o parse.
    Turn {
        n: u32,
        #[serde(default)]
        at_ms: u64,
    },
    User {
        text: String,
    },
    Tool {
        round: u32,
        name: String,
        /// Arquivo-alvo quando a chamada tem `path` (`read_file`, `write_file`, ...).
        target: Option<String>,
        chars: usize,
        blocked: bool,
        action: bool,
    },
    Answer {
        text: String,
    },
    Stop {
        reason: String,
        rounds: u32,
        tokens: u64,
    },
}

/// Metadados de uma sessao no disco (o que a lista mostra).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SessionInfo {
    pub id: String,
    pub turns: u32,
    pub bytes: u64,
    pub updated_ms: u64,
    pub last_query: String,
    pub last_stop: String,
}

/// Uma sessao aberta: identidade + caminho + contador de turnos.
#[derive(Debug, Clone)]
pub struct Session {
    id: String,
    path: PathBuf,
    turns: u32,
}

impl Session {
    /// Diretorio das sessoes de um workspace.
    pub fn dir(root: &Path) -> PathBuf {
        root.join(DIR)
    }

    /// Caminho do arquivo de uma sessao: `<raiz>/.rex/sessions/<id>.jsonl`.
    pub fn path_of(root: &Path, id: &str) -> PathBuf {
        Self::dir(root).join(format!("{id}.jsonl"))
    }

    /// Abre uma sessao existente ou cria o arquivo (com o `Header`) quando nao existe.
    pub fn open(root: &Path, id: &str, workspace: &str, model: &str) -> Session {
        let path = Self::path_of(root, id);
        let turns = if path.exists() {
            last_turn(&read(&path))
        } else {
            let header = Line::Header {
                version: VERSION,
                id: id.to_string(),
                created_ms: now_ms(),
                workspace: workspace.to_string(),
                model: model.to_string(),
            };
            let _ = append_line(&path, &header);
            0
        };
        Session {
            id: id.to_string(),
            path,
            turns,
        }
    }

    /// Cria uma sessao nova (id por tempo + pid) ja com o `Header` gravado.
    pub fn create(root: &Path, workspace: &str, model: &str) -> Session {
        Self::open(root, &new_id(), workspace, model)
    }

    pub fn id(&self) -> &str {
        &self.id
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Quantos turnos a sessao ja tem (inclui os abertos por `begin_turn`).
    pub fn turns(&self) -> u32 {
        self.turns
    }

    /// Marca o inicio de um turno e grava o pedido. Devolve o numero do turno.
    ///
    /// O numero e recalculado do **disco** (`max(Turn) + 1`), nao do contador em
    /// memoria: duas alcas da mesma sessao (a casca e o agente) numeram sem colidir.
    pub fn begin_turn(&mut self, query: &str) -> std::io::Result<u32> {
        let no_disco = last_turn(&read(&self.path));
        let n = no_disco.max(self.turns) + 1;
        self.turns = n;
        append_line(
            &self.path,
            &Line::Turn {
                n,
                at_ms: now_ms(),
            },
        )?;
        append_line(
            &self.path,
            &Line::User {
                text: cap(query, MAX_TEXT),
            },
        )?;
        Ok(n)
    }

    /// Registra uma chamada de ferramenta (auditoria + arquivos vistos pelo turno).
    pub fn tool(
        &self,
        round: u32,
        name: &str,
        target: Option<&str>,
        chars: usize,
        blocked: bool,
        action: bool,
    ) -> std::io::Result<()> {
        let line = Line::Tool {
            round,
            name: name.to_string(),
            target: target.map(|s| s.to_string()),
            chars,
            blocked,
            action,
        };
        append_line(&self.path, &line)
    }

    /// Fecha o turno com a resposta e o motivo de parada.
    pub fn end_turn(
        &self,
        answer: &str,
        reason: &str,
        rounds: u32,
        tokens: u64,
    ) -> std::io::Result<()> {
        append_line(
            &self.path,
            &Line::Answer {
                text: cap(answer, MAX_TEXT),
            },
        )?;
        append_line(
            &self.path,
            &Line::Stop {
                reason: reason.to_string(),
                rounds,
                tokens,
            },
        )
    }

    /// Todas as linhas gravadas (as invalidas sao descartadas na leitura).
    pub fn lines(&self) -> Vec<Line> {
        read(&self.path)
    }
}

/// Milissegundos desde a epoch.
pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Id de sessao: tempo zerado-padded (ordena por nome) + pid (evita colisao no mesmo ms).
pub fn new_id() -> String {
    format!("{:013}-{}", now_ms(), std::process::id())
}

/// Colapsa espacos e corta em `max` chars (em fronteira de char, nunca no meio).
pub fn clip(s: &str, max: usize) -> String {
    let clean = s.split_whitespace().collect::<Vec<_>>().join(" ");
    if clean.chars().count() <= max {
        return clean;
    }
    let head: String = clean.chars().take(max).collect();
    format!("{} [cortado em {max}]", head.trim_end())
}

/// Corta em `max` chars **preservando** quebras de linha e indentacao.
///
/// `clip` colapsa espacos porque serve ao resumo em uma linha; aqui o texto e o
/// proprio conteudo do chat (markdown, blocos de codigo) — colapsar estragaria
/// a resposta que a janela redesenha.
pub fn cap(s: &str, max: usize) -> String {
    let clean = s.trim_end();
    if clean.chars().count() <= max {
        return clean.to_string();
    }
    let head: String = clean.chars().take(max).collect();
    format!("{}\n[cortado em {max}]", head.trim_end())
}

/// Id aceitavel para virar nome de arquivo: letras, digitos, `-` e `_`.
///
/// Recusa `..` e separadores — o id chega da janela e vira caminho em `path_of`.
pub fn is_valid_id(id: &str) -> bool {
    !id.is_empty()
        && id
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
}

/// Le e faz parse tolerante de um `.jsonl`: linha invalida e ignorada, nao quebra o resto.
pub fn read(path: &Path) -> Vec<Line> {
    let Ok(raw) = std::fs::read_to_string(path) else {
        return Vec::new();
    };
    parse(&raw)
}

/// Maior numero de turno ja gravado (`0` quando ainda nao ha nenhum).
fn last_turn(lines: &[Line]) -> u32 {
    lines
        .iter()
        .filter_map(|l| match l {
            Line::Turn { n, .. } => Some(*n),
            _ => None,
        })
        .max()
        .unwrap_or(0)
}

fn parse(raw: &str) -> Vec<Line> {
    raw.lines()
        .filter(|l| !l.trim().is_empty())
        .filter_map(|l| serde_json::from_str::<Line>(l).ok())
        .collect()
}

fn append_line(path: &Path, line: &Line) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let mut f = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)?;
    let raw = serde_json::to_string(line).map_err(std::io::Error::other)?;
    writeln!(f, "{raw}")
}

/// Uma linha ja lida, com o turno de onde veio (para o resumo).
fn digests(lines: &[Line]) -> Vec<TurnDigest> {
    let mut out: Vec<TurnDigest> = Vec::new();
    let mut cur: Option<TurnDigest> = None;
    for line in lines {
        match line {
            Line::Turn { n, .. } => {
                if let Some(c) = cur.take() {
                    out.push(c);
                }
                cur = Some(TurnDigest {
                    n: *n,
                    ..Default::default()
                });
            }
            Line::User { text } => {
                if let Some(c) = cur.as_mut() {
                    c.query = text.clone();
                }
            }
            Line::Tool { name, target, .. } => {
                if let Some(c) = cur.as_mut() {
                    if let Some(t) = target {
                        let touched = matches!(
                            name.as_str(),
                            "read_file" | "read_files" | "write_file" | "edit_file"
                        );
                        if touched && !c.files.contains(t) {
                            c.files.push(t.clone());
                        }
                    }
                }
            }
            Line::Answer { text } => {
                if let Some(c) = cur.as_mut() {
                    c.answer = text.clone();
                }
            }
            Line::Stop {
                reason,
                rounds,
                tokens,
            } => {
                if let Some(c) = cur.as_mut() {
                    c.stop = reason.clone();
                    c.rounds = *rounds;
                    c.tokens = *tokens;
                }
            }
            Line::Header { .. } => {}
        }
    }
    if let Some(c) = cur.take() {
        out.push(c);
    }
    out
}

/// Resumo de um turno ja fechado (tem `Stop`).
#[derive(Default)]
struct TurnDigest {
    n: u32,
    query: String,
    answer: String,
    stop: String,
    rounds: u32,
    tokens: u64,
    files: Vec<String>,
}

/// Bloco de retomada: os ultimos `turns` turnos **fechados** da sessao, em ordem
/// cronologica, respeitando `max_chars` (descarta o mais antigo ate caber; se um turno
/// sozinho ja estoura, corta o texto).
pub fn resume_text(path: &Path, turns: usize, max_chars: usize) -> String {
    let all = read(path);
    let mut ds: Vec<TurnDigest> = digests(&all)
        .into_iter()
        .filter(|d| !d.stop.is_empty())
        .collect();
    if turns > 0 && ds.len() > turns {
        ds = ds.split_off(ds.len() - turns);
    }
    loop {
        if ds.is_empty() {
            return String::new();
        }
        let text = render(&ds);
        if text.chars().count() <= max_chars {
            return text;
        }
        if ds.len() > 1 {
            ds.remove(0);
            continue;
        }
        return clip(&text, max_chars);
    }
}

fn render(ds: &[TurnDigest]) -> String {
    let mut out = String::new();
    for d in ds {
        if !out.is_empty() {
            out.push('\n');
        }
        out.push_str(&format!("[{}] pedido: {}\n", d.n, clip(&d.query, 200)));
        if !d.answer.is_empty() {
            out.push_str(&format!("    resposta: {}\n", clip(&d.answer, 300)));
        }
        out.push_str(&format!(
            "    parada: {} · {} volta(s) · {} tokens\n",
            d.stop, d.rounds, d.tokens
        ));
        if !d.files.is_empty() {
            out.push_str(&format!("    arquivos: {}\n", d.files.join(", ")));
        }
    }
    out.trim_end().to_string()
}

/// Uma chamada de ferramenta dentro de um turno (o que a thread mostra agrupado).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ToolStep {
    pub round: u32,
    pub name: String,
    pub target: Option<String>,
    pub chars: usize,
    pub blocked: bool,
    pub action: bool,
}

/// Um turno inteiro, do pedido a parada.
///
/// `stop` ausente = turno **aberto** (a janela fechou no meio): a thread desenha
/// com `stopped = false` em vez de fingir que terminou.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Turn {
    pub n: u32,
    /// Instante em que o turno comecou (ms desde a epoch); `0` em arquivo antigo.
    pub at_ms: u64,
    pub query: String,
    pub answer: String,
    pub tools: Vec<ToolStep>,
    pub stop: Option<String>,
    pub rounds: u32,
    pub tokens: u64,
}

/// O que a janela precisa para redesenhar uma sessao inteira.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Transcript {
    pub id: String,
    /// Turnos em ordem cronologica (sempre `n` crescente).
    pub turns: Vec<Turn>,
    /// Total de linhas lidas do `.jsonl` (auditoria: quantas sobreviveram ao parse).
    pub lines: usize,
    /// Quantos turnos ficaram **sem** `Stop` (fecham a sessao em aberto).
    pub open: usize,
}

/// Reconstroi os turnos de um arquivo de sessao, em ordem cronologica.
///
/// A leitura e **tolerante** (como todo o resto do formato): linha invalida ja foi
/// descartada por `read`, e o que nao pertence a nenhum turno (o `Header`) e ignorado.
/// Pedido/resposta ausentes viram string vazia — nunca erro.
pub fn transcript(path: &Path, id: &str) -> Transcript {
    let lines = read(path);
    let total = lines.len();
    let mut turns: Vec<Turn> = Vec::new();
    let mut cur: Option<Turn> = None;
    for line in lines {
        match line {
            Line::Turn { n, at_ms } => {
                if let Some(c) = cur.take() {
                    turns.push(c);
                }
                cur = Some(Turn {
                    n,
                    at_ms,
                    query: String::new(),
                    answer: String::new(),
                    tools: Vec::new(),
                    stop: None,
                    rounds: 0,
                    tokens: 0,
                });
            }
            Line::User { text } => {
                if let Some(c) = cur.as_mut() {
                    c.query = text;
                }
            }
            Line::Tool {
                round,
                name,
                target,
                chars,
                blocked,
                action,
            } => {
                if let Some(c) = cur.as_mut() {
                    c.tools.push(ToolStep {
                        round,
                        name,
                        target,
                        chars,
                        blocked,
                        action,
                    });
                }
            }
            Line::Answer { text } => {
                if let Some(c) = cur.as_mut() {
                    c.answer = text;
                }
            }
            Line::Stop {
                reason,
                rounds,
                tokens,
            } => {
                if let Some(c) = cur.as_mut() {
                    c.stop = Some(reason);
                    c.rounds = rounds;
                    c.tokens = tokens;
                }
            }
            Line::Header { .. } => {}
        }
    }
    if let Some(c) = cur.take() {
        turns.push(c);
    }
    let open = turns.iter().filter(|t| t.stop.is_none()).count();
    Transcript {
        id: id.to_string(),
        turns,
        lines: total,
        open,
    }
}

/// Sessoes de um workspace, **mais recente primeiro** (o id comeca pelo tempo zerado).
pub fn list(root: &Path) -> Vec<SessionInfo> {
    let mut out: Vec<SessionInfo> = Vec::new();
    let Ok(entries) = std::fs::read_dir(Session::dir(root)) else {
        return out;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|s| s.to_str()) != Some("jsonl") {
            continue;
        }
        let Some(id) = path.file_stem().and_then(|s| s.to_str()) else {
            continue;
        };
        if id.is_empty() {
            continue;
        }
        let lines = read(&path);
        let turns = lines
            .iter()
            .filter_map(|l| match l {
                Line::Turn { n, .. } => Some(*n),
                _ => None,
            })
            .max()
            .unwrap_or(0);
        let last_query = lines
            .iter()
            .rev()
            .find_map(|l| match l {
                Line::User { text } => Some(text.clone()),
                _ => None,
            })
            .unwrap_or_default();
        let last_stop = lines
            .iter()
            .rev()
            .find_map(|l| match l {
                Line::Stop { reason, .. } => Some(reason.clone()),
                _ => None,
            })
            .unwrap_or_default();
        let meta = entry.metadata().ok();
        out.push(SessionInfo {
            id: id.to_string(),
            turns,
            bytes: meta.as_ref().map(|m| m.len()).unwrap_or(0),
            updated_ms: meta
                .as_ref()
                .and_then(|m| m.modified().ok())
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_millis() as u64)
                .unwrap_or(0),
            last_query,
            last_stop,
        });
    }
    out.sort_by(|a, b| b.id.cmp(&a.id));
    out
}

/// Id da sessao mais recente do workspace.
pub fn latest(root: &Path) -> Option<String> {
    list(root).into_iter().next().map(|s| s.id)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-sess-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn sessao_grava_header_turno_ferramenta_e_parada() {
        let dir = temp_dir("basico");
        let mut s = Session::create(&dir, "ws", "modelo");
        assert_eq!(s.turns(), 0);
        let n = s.begin_turn("crie notas.md").unwrap();
        assert_eq!(n, 1);
        s.tool(1, "write_file", Some("notas.md"), 120, false, true)
            .unwrap();
        s.end_turn("criei notas.md", "completed", 2, 900).unwrap();

        let lines = s.lines();
        assert!(matches!(&lines[0], Line::Header { version, .. } if *version == VERSION));
        assert!(
            matches!(&lines[1], Line::Turn { n: 1, at_ms } if *at_ms > 0),
            "o Turn grava o instante em que comecou: {:?}",
            lines[1]
        );
        assert_eq!(
            lines[2],
            Line::User {
                text: "crie notas.md".into()
            }
        );
        assert!(
            matches!(&lines[3], Line::Tool { name, action, .. } if name == "write_file" && *action)
        );
        assert!(matches!(&lines[5], Line::Stop { reason, .. } if reason == "completed"));
        assert!(s.path().ends_with(format!("{}.jsonl", s.id())));
        assert!(s
            .path()
            .to_string_lossy()
            .replace('\\', "/")
            .contains(".rex/sessions"));
    }

    #[test]
    fn reabrir_a_sessao_continua_a_numeracao_dos_turnos() {
        let dir = temp_dir("reabrir");
        let mut s = Session::create(&dir, "ws", "m");
        s.begin_turn("um").unwrap();
        s.end_turn("a1", "completed", 1, 10).unwrap();
        let id = s.id().to_string();

        let mut again = Session::open(&dir, &id, "ws", "m");
        assert_eq!(again.turns(), 1);
        assert_eq!(again.begin_turn("dois").unwrap(), 2);
        let linhas = again.lines();
        assert_eq!(
            linhas
                .iter()
                .filter(|l| matches!(l, Line::Turn { .. }))
                .count(),
            2
        );
        // O header nao e reescrito.
        assert_eq!(
            linhas
                .iter()
                .filter(|l| matches!(l, Line::Header { .. }))
                .count(),
            1
        );
    }

    #[test]
    fn retomada_traz_so_turnos_fechados_e_respeita_o_limite() {
        let dir = temp_dir("retomada");
        let mut s = Session::create(&dir, "ws", "m");
        for i in 1..=4 {
            s.begin_turn(&format!("pedido {i}")).unwrap();
            s.tool(
                1,
                "read_file",
                Some(&format!("src/f{i}.rs")),
                10,
                false,
                false,
            )
            .unwrap();
            s.end_turn(&format!("resposta {i}"), "completed", i, 100)
                .unwrap();
        }
        // Turno aberto sem Stop: nao entra na retomada.
        let mut aberto = Session::open(&dir, s.id(), "ws", "m");
        aberto.begin_turn("pedido em andamento").unwrap();

        let txt = resume_text(&s.path(), 2, 10_000);
        assert!(!txt.contains("pedido 1"), "{txt}");
        assert!(!txt.contains("pedido 2"), "{txt}");
        assert!(txt.contains("[3] pedido: pedido 3"), "{txt}");
        assert!(txt.contains("[4] pedido: pedido 4"), "{txt}");
        assert!(txt.contains("src/f4.rs"), "{txt}");
        assert!(!txt.contains("em andamento"), "{txt}");

        let curto = resume_text(&s.path(), 4, 120);
        assert!(curto.chars().count() <= 120, "{}", curto.chars().count());
    }

    #[test]
    fn sessao_sem_turno_fechado_nao_gera_retomada() {
        let dir = temp_dir("vazia");
        let mut s = Session::create(&dir, "ws", "m");
        s.begin_turn("nada ainda").unwrap();
        assert_eq!(resume_text(&s.path(), 3, 1_000), "");
    }

    #[test]
    fn list_ordena_do_mais_recente_e_resume_o_ultimo_pedido() {
        let dir = temp_dir("list");
        let mut a = Session::create(&dir, "ws", "m");
        a.begin_turn("antigo").unwrap();
        a.end_turn("ok", "completed", 1, 1).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(5));
        let mut b = Session::create(&dir, "ws", "m");
        b.begin_turn("novo").unwrap();
        b.tool(1, "write_file", Some("x.md"), 5, false, true)
            .unwrap();
        b.end_turn("feito", "turn_ceiling", 3, 42).unwrap();

        let listed = list(&dir);
        assert_eq!(listed.len(), 2);
        assert_eq!(listed[0].id, b.id());
        assert_eq!(listed[0].turns, 1);
        assert_eq!(listed[0].last_query, "novo");
        assert_eq!(listed[0].last_stop, "turn_ceiling");
        assert!(listed[0].bytes > 0);
        assert_eq!(latest(&dir).as_deref(), Some(b.id()));
    }

    #[test]
    fn jsonl_corrompido_nao_quebra_a_leitura() {
        let dir = temp_dir("corrompido");
        let mut s = Session::create(&dir, "ws", "m");
        s.begin_turn("vai").unwrap();
        s.end_turn("sim", "completed", 1, 1).unwrap();
        let mut raw = std::fs::read_to_string(s.path()).unwrap();
        raw.push_str("{lixo nao json}\n\n{\"kind\":\"desconhecido\"}\n");
        std::fs::write(s.path(), raw).unwrap();

        let lines = s.lines();
        // Header + Turn + User + Answer + Stop: as duas linhas de lixo sao descartadas.
        assert_eq!(lines.len(), 5, "{lines:?}");
        assert!(resume_text(s.path(), 3, 500).contains("pedido: vai"));
    }

    #[test]
    fn clip_colapsa_espacos_e_corta_em_fronteira_de_char() {
        assert_eq!(clip("a   b\n c", 100), "a b c");
        let longo = "á".repeat(10);
        let c = clip(&longo, 4);
        assert!(c.starts_with("áááá"), "{c}");
        assert!(c.contains("[cortado em 4]"), "{c}");
    }

    #[test]
    fn transcript_reconstroi_turnos_com_pedido_ferramentas_e_parada() {
        let dir = temp_dir("transcript");
        let mut s = Session::create(&dir, "ws", "m");
        s.begin_turn("leia a.rs").unwrap();
        s.tool(1, "read_file", Some("a.rs"), 120, false, false)
            .unwrap();
        s.tool(2, "write_file", Some("b.rs"), 80, false, true)
            .unwrap();
        s.end_turn("li e escrevi", "completed", 2, 900).unwrap();

        let t = transcript(&s.path(), s.id());
        assert_eq!(t.id, s.id());
        assert_eq!(t.turns.len(), 1);
        assert_eq!(t.open, 0);
        let turn = &t.turns[0];
        assert_eq!(turn.n, 1);
        assert_eq!(turn.query, "leia a.rs");
        assert_eq!(turn.answer, "li e escrevi");
        assert_eq!(turn.stop.as_deref(), Some("completed"));
        assert_eq!(turn.rounds, 2);
        assert_eq!(turn.tokens, 900);
        assert_eq!(turn.tools.len(), 2);
        assert_eq!(turn.tools[1].name, "write_file");
        assert_eq!(turn.tools[1].target.as_deref(), Some("b.rs"));
        assert!(turn.tools[1].action);
        // Header + Turn + User + 2 Tool + Answer + Stop = 7 linhas.
        assert_eq!(t.lines, 7, "linhas={}", t.lines);
    }

    #[test]
    fn transcript_mantem_varios_turnos_e_marca_o_aberto() {
        let dir = temp_dir("transcript-multi");
        let mut s = Session::create(&dir, "ws", "m");
        s.begin_turn("um").unwrap();
        s.end_turn("r1", "completed", 1, 10).unwrap();
        s.begin_turn("dois").unwrap();
        s.tool(1, "list_files", None, 5, false, false).unwrap();
        // Segundo turno sem `Stop`: a janela fechou no meio.

        let t = transcript(&s.path(), s.id());
        assert_eq!(t.turns.len(), 2, "{:?}", t.turns);
        assert_eq!(t.turns[0].n, 1);
        assert_eq!(t.turns[1].n, 2);
        assert_eq!(t.turns[1].query, "dois");
        assert!(t.turns[1].stop.is_none(), "turno aberto");
        assert_eq!(t.open, 1);
    }

    #[test]
    fn transcript_de_sessao_inexistente_e_vazio_sem_panico() {
        let dir = temp_dir("transcript-vazio");
        let t = transcript(&Session::path_of(&dir, "nao-existe"), "nao-existe");
        assert!(t.turns.is_empty());
        assert_eq!(t.open, 0);
        assert_eq!(t.lines, 0);
        assert_eq!(t.id, "nao-existe");
    }

    #[test]
    fn turn_de_arquivo_antigo_sem_at_ms_le_como_zero() {
        // O `at_ms` entrou depois do formato v1: arquivo gravado antes dele continua
        // legivel e o turno aparece como "sem data" em vez de quebrar o parse.
        let dir = temp_dir("at-ms-antigo");
        let path = Session::path_of(&dir, "antiga");
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        let raw = [
            r#"{"kind":"header","version":1,"id":"antiga","created_ms":1,"workspace":"ws","model":"m"}"#,
            r#"{"kind":"turn","n":1}"#,
            r#"{"kind":"user","text":"antigo"}"#,
            r#"{"kind":"stop","reason":"completed","rounds":1,"tokens":7}"#,
        ]
        .join("\n");
        std::fs::write(&path, raw).unwrap();

        let t = transcript(&path, "antiga");
        assert_eq!(t.turns.len(), 1, "{:?}", t.turns);
        assert_eq!(t.turns[0].n, 1);
        assert_eq!(t.turns[0].at_ms, 0, "sem data = 0, nunca erro");
        assert_eq!(t.turns[0].query, "antigo");
    }

    #[test]
    fn cap_preserva_quebras_de_linha_e_corta_em_fronteira_de_char() {
        let texto = "linha 1\n  linha 2\n\n```rust\nfn a() {}\n```";
        assert_eq!(cap(texto, 1_000), texto, "nao mexe no que cabe");
        let c = cap(&"á".repeat(10), 4);
        assert!(c.starts_with("áááá"), "{c}");
        assert!(c.contains("[cortado em 4]"), "{c}");
        // Diferente de `clip`: o espaco e a indentacao continuam la.
        assert_eq!(cap("a   b\n c  ", 100), "a   b\n c");
    }

    #[test]
    fn id_invalido_e_recusado() {
        assert!(is_valid_id("1797605035400-1234"));
        assert!(is_valid_id("sess_1"));
        assert!(!is_valid_id(""));
        assert!(!is_valid_id("../fora"));
        assert!(!is_valid_id("a/b"));
        assert!(!is_valid_id("a\\b"));
        assert!(!is_valid_id("com espaco"));
    }

    #[test]
    fn id_ordena_por_tempo_e_difere() {
        let a = new_id();
        std::thread::sleep(std::time::Duration::from_millis(2));
        let b = new_id();
        assert!(b > a, "{a} !< {b}");
        assert_eq!(a.len(), b.len());
    }

    #[test]
    fn diretorio_de_sessao_fica_sob_dot_rex() {
        let root = Path::new("C:/proj");
        let dir = Session::dir(root);
        assert!(dir.ends_with(Path::new(".rex").join("sessions")), "{dir:?}");
        assert!(Session::path_of(root, "s1").ends_with("s1.jsonl"));
    }

    #[test]
    fn escrita_em_caminho_invalido_devolve_erro_sem_panico() {
        let dir = temp_dir("erro");
        let mut s = Session::create(&dir, "ws", "m");
        // Torna o diretorio das sessoes um arquivo: a escrita tem de falhar, nao explodir.
        let _ = std::fs::remove_dir_all(Session::dir(&dir));
        std::fs::write(Session::dir(&dir), b"nao sou diretorio").unwrap();
        let mut novo = Session::open(&dir, "x", "ws", "m");
        assert!(novo.begin_turn("vai falhar").is_err());
        assert_eq!(s.begin_turn("idem").is_err(), true);
    }
}
