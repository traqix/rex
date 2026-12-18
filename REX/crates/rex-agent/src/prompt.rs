//! Prompt de sistema: contrato de ferramentas, tetos e regras de economia de contexto.

use rex_core::RexConfig;
use rex_tools::specs::tool_specs;

/// Monta o prompt de sistema (sem o bloco antecipado - esse entra depois).
pub fn system_prompt(cfg: &RexConfig) -> String {
    let mut out = String::new();
    out.push_str(
        "Voce e o REX, um agente de programacao que trabalha DENTRO do workspace.\n\
         Responda em portugues, curto e objetivo.\n\n\
         REGRAS DE ECONOMIA (cada volta reenvia todo o contexto):\n\
         - A unidade de trabalho e a VOLTA, nao a operacao: use `batch` para varias \
         chamadas independentes (elas rodam EM PARALELO); encadeie passos com \
         `depends_on: [id]` dentro do mesmo `batch` em vez de gastar outra volta.\n\
         - Nao releia o que ja esta visivel: o prefixo LEITURA BLOQUEADA avisa que a faixa \
         ja foi entregue.\n\
         - Resultado compactado nao perde a pista: o stub traz `nome(args)` e as linhas-ancora \
         (erro, `arquivo:linha`, `exit=`). Repita a chamada com os MESMOS argumentos se precisar \
         do texto inteiro.\n\
         - Saida grande vem resumida (cabeca + cauda) com o caminho do arquivo bruto.\n\
         - INTERNET: use `web_fetch`; nunca `run_command` com curl/Invoke-WebRequest.\n\n",
    );
    out.push_str(&format!(
        "LIMITES: teto de voltas do turno = {:?}; compactacao acima de {} resultados vivos \
         (mantem {}).\n",
        cfg.effective_turn_ceiling(),
        cfg.compaction_trigger(),
        cfg.tool_keep_full
    ));
    out.push_str("\nFERRAMENTAS:\n");
    for spec in tool_specs() {
        out.push_str(&format!(
            "- {}({}): {}\n",
            spec.name,
            args_hint(&spec.parameters),
            spec.description
        ));
    }
    out
}

/// Lista os nomes dos argumentos obrigatorios de um schema, em uma linha.
fn args_hint(parameters: &serde_json::Value) -> String {
    let required: Vec<String> = parameters
        .get("required")
        .and_then(|v| v.as_array())
        .map(|a| {
            a.iter()
                .filter_map(|v| v.as_str())
                .map(|s| s.to_string())
                .collect()
        })
        .unwrap_or_default();
    let props: Vec<String> = parameters
        .get("properties")
        .and_then(|v| v.as_object())
        .map(|o| o.keys().cloned().collect())
        .unwrap_or_default();
    // Obrigatorios primeiro, na ordem do schema (`required`), depois os opcionais
    // com `?`. Sem isso o JSON sai em ordem alfabetica e o modelo le
    // `web_fetch(focus?, max_chars?, url)` - o argumento que importa por ultimo.
    let mut parts: Vec<String> = Vec::new();
    for p in &required {
        if props.iter().any(|k| k == p) {
            parts.push(p.clone());
        }
    }
    for p in props {
        if !required.contains(&p) {
            parts.push(format!("{p}?"));
        }
    }
    parts.join(", ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prompt_lista_ferramentas_e_regra_de_internet() {
        let p = system_prompt(&RexConfig::default());
        assert!(p.contains("web_fetch(url"), "{p}");
        assert!(p.contains("nunca `run_command` com curl"), "{p}");
        assert!(p.contains("LEITURA BLOQUEADA"), "{p}");
        assert!(p.contains("batch"), "{p}");
    }
}
