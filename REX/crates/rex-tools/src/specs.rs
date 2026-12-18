//! Esquemas das ferramentas expostas ao modelo (`TOOL_SPECS` do harness Python).
//!
//! `specs` e a unica fonte de verdade: o `batch` e o despacho derivam daqui.

use rex_core::ToolSchema;

fn schema(properties: serde_json::Value, required: &[&str]) -> serde_json::Value {
    serde_json::json!({
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": false
    })
}

/// Todas as ferramentas do chassi, na ordem em que aparecem no prompt.
pub fn tool_specs() -> Vec<ToolSchema> {
    vec![
        ToolSchema {
            name: "list_files".into(),
            description: "Lista arquivos e pastas do workspace. Use em vez de shell.".into(),
            parameters: schema(
                serde_json::json!({
                    "path": {"type": "string", "description": "subpasta (padrao: raiz)"},
                    "pattern": {"type": "string", "description": "filtro de nome, ex: *.rs"},
                    "recursive": {"type": "boolean"}
                }),
                &[],
            ),
        },
        ToolSchema {
            name: "read_file".into(),
            description: "Le um arquivo. Sem offset/limit traz o arquivo inteiro; com eles traz a faixa numerada. Faixa ja entregue devolve LEITURA BLOQUEADA.".into(),
            parameters: schema(
                serde_json::json!({
                    "path": {"type": "string"},
                    "offset": {"type": "integer", "description": "1a linha (1-based)"},
                    "limit": {"type": "integer", "description": "linhas a ler"}
                }),
                &["path"],
            ),
        },
        ToolSchema {
            name: "read_files".into(),
            description: "Le varios arquivos numa chamada. Cada um vem como '=== caminho ==='. Em 'paths' cada item e o caminho (usa o limit do topo) ou um objeto {path, offset, limit} para dar faixa propria aquele arquivo.".into(),
            parameters: schema(
                serde_json::json!({
                    "paths": {
                        "type": "array",
                        "items": {
                            "oneOf": [
                                {"type": "string"},
                                {
                                    "type": "object",
                                    "properties": {
                                        "path": {"type": "string"},
                                        "offset": {"type": "integer"},
                                        "limit": {"type": "integer"}
                                    },
                                    "required": ["path"]
                                }
                            ]
                        }
                    },
                    "offset": {"type": "integer", "description": "1a linha comum a todos (1-based)"},
                    "limit": {"type": "integer", "description": "linhas por arquivo (padrao 120)"}
                }),
                &["paths"],
            ),
        },
        ToolSchema {
            name: "search_text".into(),
            description: "Busca texto/regex em arquivo ou pasta. Devolve 'caminho:linha: texto'.".into(),
            parameters: schema(
                serde_json::json!({
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "context": {"type": "integer"},
                    "ignore_case": {"type": "boolean"},
                    "max_results": {"type": "integer"}
                }),
                &["pattern"],
            ),
        },
        ToolSchema {
            name: "write_file".into(),
            description: "Cria ou sobrescreve um arquivo de texto (caminho relativo ao workspace).".into(),
            parameters: schema(
                serde_json::json!({
                    "path": {"type": "string"},
                    "content": {"type": "string"}
                }),
                &["path", "content"],
            ),
        },
        ToolSchema {
            name: "edit_file".into(),
            description: "Substitui um trecho exato (old_text precisa ser unico) por new_text.".into(),
            parameters: schema(
                serde_json::json!({
                    "path": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"}
                }),
                &["path", "old_text", "new_text"],
            ),
        },
        ToolSchema {
            name: "run_command".into(),
            description: "Executa um comando no shell do workspace. Saida grande vai para .rex/toolout/ e volta cabeca+cauda. Use so quando nao houver ferramenta melhor.".into(),
            parameters: schema(
                serde_json::json!({
                    "command": {"type": "string"},
                    "timeout_ms": {"type": "integer"}
                }),
                &["command"],
            ),
        },
        ToolSchema {
            name: "web_fetch".into(),
            description: "Baixa uma pagina http(s), REMOVE html/script/style/nav/footer e devolve SO o texto util em blocos §n. Use em vez de run_command com curl/Invoke-WebRequest.".into(),
            parameters: schema(
                serde_json::json!({
                    "url": {"type": "string"},
                    "max_chars": {"type": "integer"},
                    "focus": {"type": "string", "description": "termo para priorizar blocos"}
                }),
                &["url"],
            ),
        },
        ToolSchema {
            name: "batch".into(),
            description: "Executa VARIAS ferramentas numa unica chamada (economiza voltas). Chamadas sem depends_on rodam em PARALELO na mesma onda; quem depende de outra espera a onda dela. Nao use para o que depende do resultado de outra chamada - use depends_on.".into(),
            parameters: serde_json::json!({
                "type": "object",
                "properties": {
                    "calls": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "nome da chamada (para depends_on)"},
                                "tool": {"type": "string"},
                                "args": {"type": "object"},
                                "depends_on": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "ids que precisam terminar antes"
                                }
                            },
                            "required": ["tool"]
                        }
                    }
                },
                "required": ["calls"],
                "additionalProperties": false
            }),
        },
    ]
}

/// Esquemas do canal da equipe (ADR-027): so entram quando o agente tem `Member`.
///
/// Fora de uma equipe o modelo nem ve essas ferramentas - assim o prompt de um
/// agente sozinho nao promete um canal que nao existe.
pub fn bus_specs() -> Vec<rex_core::ToolSchema> {
    vec![
        ToolSchema {
            name: "send_message".into(),
            description: "Envia mensagem pelo canal da equipe para um participante, para alguns ou para todos ([\"*\"]). Use kind='handoff' para passar a tarefa, 'ask' para perguntar, 'done' para avisar que sua parte terminou.".into(),
            parameters: schema(
                serde_json::json!({
                    "to": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "nomes de destino; [\"*\"] para todos"
                    },
                    "content": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "description": "note | handoff | ask | done"
                    }
                }),
                &["content"],
            ),
        },
        ToolSchema {
            name: "read_messages".into(),
            description: "Le as mensagens nao lidas que chegaram no canal para voce (avanca o cursor).".into(),
            parameters: serde_json::json!({
                "type": "object",
                "properties": {},
                "additionalProperties": false
            }),
        },
    ]
}

/// Especificacoes que valem para este turno: as normais + o canal so se houver equipe.
pub fn tool_specs_for(member: bool) -> Vec<rex_core::ToolSchema> {
    let mut specs = tool_specs();
    if member {
        specs.extend(bus_specs());
    }
    specs
}

/// Nomes das ferramentas, na ordem de `tool_specs`.
pub fn tool_names() -> Vec<&'static str> {
    vec![
        "list_files",
        "read_file",
        "read_files",
        "search_text",
        "write_file",
        "edit_file",
        "run_command",
        "web_fetch",
        "batch",
    ]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn specs_e_names_cobrem_as_mesmas_ferramentas() {
        let specs: Vec<String> = tool_specs().into_iter().map(|s| s.name).collect();
        assert_eq!(specs, tool_names());
    }

    #[test]
    fn toda_spec_tem_parameters_objeto_e_required_existente() {
        for s in tool_specs() {
            assert_eq!(s.parameters["type"], "object", "{}", s.name);
            let props = s.parameters["properties"].as_object().expect("properties");
            for req in s.parameters["required"].as_array().unwrap() {
                let k = req.as_str().unwrap();
                assert!(
                    props.contains_key(k),
                    "{}: required '{}' nao existe",
                    s.name,
                    k
                );
            }
        }
    }

    #[test]
    fn web_fetch_ensina_a_nao_usar_shell() {
        let spec = tool_specs()
            .into_iter()
            .find(|s| s.name == "web_fetch")
            .unwrap();
        assert!(spec.description.contains("Use em vez de run_command"));
    }
}
