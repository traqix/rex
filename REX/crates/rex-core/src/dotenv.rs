//! Carregador minimo de `.env` — **sem dependencia externa** (mesmo espirito de `keys.rs`).
//!
//! Por que existe: o `rex` lia tudo por `std::env::var`, mas nada no binario abria o
//! `.env`. Resultado pratico: `REX/.env` com `OPENROUTER_API_KEY` e `MODEL` era
//! simplesmente ignorado e a CLI respondia "defina REX_API_KEY (ou OPENROUTER_API_KEY)".
//!
//! Regras (as mesmas do `dotenvy`/`python-dotenv`, que o harness Python usava):
//!
//! - **Precedencia**: variavel de ambiente real > arquivo `.env` > default do codigo.
//!   O loader nunca sobrescreve uma variavel ja definida no processo.
//! - Comentarios em linha propria (`# ...`) e no fim de valor sem aspas (`X=1 # oi`).
//! - `export X=1` aceito (arquivos que servem para `source` em sh).
//! - Aspas simples (literal) e duplas (com `\n`, `\t`, `\\`, `\"`).
//! - CRLF e BOM (arquivos salvos no Notepad) sao tolerados.
//! - Valor vazio e tratado como "nao definido" (nao bloqueia um `.env` mais especifico).
//!
//! Onde procura: a partir de cada raiz — pasta do workspace, diretorio atual e pasta do
//! executavel — subindo os ancestrais (ate [`MAX_ANCESTORS`] niveis) e parando no
//! primeiro `.env` achado em cada cadeia.

use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

/// Quantos niveis subir procurando `.env` (cobre `crates/x/src` -> raiz do projeto).
const MAX_ANCESTORS: usize = 6;

/// Arquivos ja carregados nesta execucao (idempotencia: `with_env` roda varias vezes).
fn loaded() -> &'static Mutex<Vec<PathBuf>> {
    static LOADED: OnceLock<Mutex<Vec<PathBuf>>> = OnceLock::new();
    LOADED.get_or_init(|| Mutex::new(Vec::new()))
}

/// Le um arquivo `.env` e devolve os pares na ordem em que aparecem.
///
/// Funcao pura: nao toca o ambiente nem o disco (o chamador le o texto). Assim o
/// parser inteiro e testavel sem `set_var` — que e global e suja os testes irmãos.
pub fn parse(text: &str) -> Vec<(String, String)> {
    let mut out = Vec::new();

    for (index, raw) in text.lines().enumerate() {
        // BOM so pode aparecer no inicio do arquivo.
        let raw = if index == 0 {
            raw.trim_start_matches('\u{feff}')
        } else {
            raw
        };
        let line = raw.trim();

        if line.is_empty() || line.starts_with('#') {
            continue;
        }

        // `export KEY=VAL` (arquivo usado tambem por `source` no shell).
        let line = match line.strip_prefix("export") {
            Some(rest) if rest.starts_with(char::is_whitespace) => rest.trim_start(),
            _ => line,
        };

        let Some((key, value)) = line.split_once('=') else {
            continue;
        };

        let key = key.trim();

        if key.is_empty() || !key_valida(key) {
            continue;
        }

        out.push((key.to_string(), parse_value(value.trim())));
    }

    out
}

fn key_valida(key: &str) -> bool {
    let mut chars = key.chars();

    match chars.next() {
        Some(c) if c.is_ascii_alphabetic() || c == '_' => {}
        _ => return false,
    }

    chars.all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '.')
}

/// Valor de `KEY=<aqui>`, tirando aspas e comentario de fim de linha.
fn parse_value(raw: &str) -> String {
    let mut chars = raw.chars();

    match chars.next() {
        Some('"') => {
            let mut out = String::new();
            let mut escaped = false;

            for c in chars {
                if escaped {
                    out.push(match c {
                        'n' => '\n',
                        't' => '\t',
                        'r' => '\r',
                        other => other,
                    });
                    escaped = false;
                } else if c == '\\' {
                    escaped = true;
                } else if c == '"' {
                    break;
                } else {
                    out.push(c);
                }
            }

            out
        }
        // Aspas simples: literal, nada de escape (como no shell).
        Some('\'') => chars.take_while(|c| *c != '\'').collect(),
        _ => {
            // Comentario so quando o `#` e precedido de espaco — `sk-ab#cd` fica inteiro.
            let mut out = String::new();
            let mut anterior_espaco = false;

            for c in raw.chars() {
                if c == '#' && anterior_espaco {
                    break;
                }
                anterior_espaco = c.is_whitespace();
                out.push(c);
            }

            out.trim_end().to_string()
        }
    }
}

/// Le um `.env` e define no processo o que ainda nao existir. `true` se leu o arquivo.
fn load_file(path: &Path) -> bool {
    let Ok(text) = std::fs::read_to_string(path) else {
        return false;
    };

    for (key, value) in parse(&text) {
        if value.is_empty() {
            continue;
        }
        // Precedencia: o ambiente real manda; o `.env` so preenche buraco.
        if std::env::var_os(&key).is_none() {
            std::env::set_var(&key, &value);
        }
    }

    true
}

/// Carrega o `.env` a partir de `workspace`, do diretorio atual e do executavel.
///
/// Idempotente: chamar de novo nao rele o que ja foi lido nem sobrescreve nada.
/// Devolve os arquivos carregados por **esta** chamada.
pub fn load_for(workspace: &Path) -> Vec<PathBuf> {
    let mut roots: Vec<PathBuf> = vec![absolute(workspace)];

    if let Ok(cwd) = std::env::current_dir() {
        roots.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            roots.push(dir.to_path_buf());
        }
    }

    let mut carregados = Vec::new();
    let mut ja_vistos = loaded().lock().unwrap_or_else(|e| e.into_inner());

    for root in roots {
        for dir in root.ancestors().take(MAX_ANCESTORS) {
            let candidate = dir.join(".env");

            if !candidate.is_file() || ja_vistos.contains(&candidate) {
                continue;
            }

            // Marca antes de ler: um erro de I/O nao vira laco em chamadas seguintes.
            ja_vistos.push(candidate.clone());

            if load_file(&candidate) {
                carregados.push(candidate);
            }

            // O `.env` mais proximo vence: nao sobe mais por esta cadeia.
            break;
        }
    }

    carregados
}

/// Devolve o caminho absoluto quando possivel (relativos confundem `ancestors`).
fn absolute(path: &Path) -> PathBuf {
    if path.is_absolute() {
        return path.to_path_buf();
    }

    std::path::absolute(path).unwrap_or_else(|_| {
        std::env::current_dir()
            .map(|cwd| cwd.join(path))
            .unwrap_or_else(|_| path.to_path_buf())
    })
}

/// Primeira variavel definida entre `names`, com o valor ja aparado.
///
/// Serve para aceitar o vocabulario do harness Python (`MODEL`, `OPENROUTER_BASE_URL`)
/// e o do REX (`REX_MODEL`, `REX_BASE_URL`) sem obrigar a reescrever o `.env`.
pub fn env_first(names: &[&str]) -> Option<String> {
    pick(names, |name| std::env::var(name).ok())
}

/// Nucleo testavel de [`env_first`] (o teste injeta o "ambiente").
fn pick<F>(names: &[&str], lookup: F) -> Option<String>
where
    F: Fn(&str) -> Option<String>,
{
    names.iter().find_map(|name| {
        lookup(name)
            .map(|v| v.trim().to_string())
            .filter(|v| !v.is_empty())
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_le_pares_e_ignora_comentarios() {
        let pares = parse("# comentario\nMODEL=inclusionai/ling-3.0-flash\n\nREX_WEB=off\n");
        assert_eq!(
            pares,
            vec![
                (
                    "MODEL".to_string(),
                    "inclusionai/ling-3.0-flash".to_string()
                ),
                ("REX_WEB".to_string(), "off".to_string()),
            ]
        );
    }

    #[test]
    fn parse_aceita_aspas_e_export() {
        let pares = parse("export A=\"com espaco\"\nB='literal $x'\nC=valor # comentario\n");
        assert_eq!(pares[0].1, "com espaco");
        assert_eq!(pares[1].1, "literal $x");
        assert_eq!(pares[2].1, "valor");
    }

    #[test]
    fn parse_tolera_crlf_bom_e_valor_com_cerquilha() {
        let pares = parse("\u{feff}KEY=sk-ab#cd\r\nVAZIO=\r\n");
        assert_eq!(pares[0].0, "KEY");
        // `#` sem espaco antes faz parte do valor (chave de API nao pode ser cortada).
        assert_eq!(pares[0].1, "sk-ab#cd");
        assert_eq!(pares[1].1, "");
    }

    #[test]
    fn parse_ignora_linha_sem_igual_e_chave_invalida() {
        let pares = parse("lixo\n=valor\n1CHAVE=x\nOK=1\n");
        assert_eq!(pares, vec![("OK".to_string(), "1".to_string())]);
    }

    #[test]
    fn parse_aceita_valor_com_igual_dentro() {
        let pares = parse("URL=https://exemplo.com/x?a=1&b=2\n");
        assert_eq!(pares[0].1, "https://exemplo.com/x?a=1&b=2");
    }

    #[test]
    fn env_first_pega_o_primeiro_preenchido() {
        let vazio = std::collections::HashMap::<&str, &str>::new();
        let achado = pick(&["REX_MODEL", "MODEL"], |n| {
            vazio.get(n).map(|v| v.to_string())
        });
        assert_eq!(achado, None);

        let mut amb = std::collections::HashMap::new();
        amb.insert("MODEL", "  inclusionai/ling-3.0-flash  ");
        let achado = pick(&["REX_MODEL", "MODEL"], |n| {
            amb.get(n).map(|v| v.to_string())
        });
        assert_eq!(achado.as_deref(), Some("inclusionai/ling-3.0-flash"));
    }

    #[test]
    fn load_for_encontra_o_env_subindo_ancestrais() {
        let dir = std::env::temp_dir().join(format!("rex-dotenv-{}", std::process::id()));
        let fundo = dir.join("a").join("b").join("c");
        std::fs::create_dir_all(&fundo).expect("criar dirs");
        std::fs::write(dir.join(".env"), "REX_TESTE_DOTENV=ok\n").expect("escrever .env");

        let achados = load_for(&fundo);

        assert!(achados.contains(&dir.join(".env")), "achou: {achados:?}");
        assert_eq!(std::env::var("REX_TESTE_DOTENV").as_deref(), Ok("ok"));

        // Segunda chamada nao recarrega nem duplica.
        let denovo = load_for(&fundo);
        assert!(denovo.is_empty(), "esperava idempotencia, veio {denovo:?}");

        let _ = std::fs::remove_dir_all(&dir);
    }
}
