//! Releitura de faixa ja compactada (F7.20/F7.21, ADR-037/ADR-038).
//!
//! A compactacao (ADR-021) estiga o resultado antigo: o texto inteiro sai e fica o
//! stub. O grant daquela faixa vai com ele, entao reler volta a ser permitido - mas
//! reler a MESMA faixa gastaria a janela inteira outra vez, e a compactacao viraria
//! ping-pong.
//!
//! Aqui o chassi reconhece a repeticao **por argumento** (nao por heuristica de
//! texto): mesma ferramenta + mesmos argumentos de uma chamada estigada. Nesse caso
//! o indice diz quais simbolos havia na faixa entregue e a faixa e **ampliada ate o
//! simbolo inteiro** - o modelo recebe a funcao completa, e nao um pedaco cortado
//! que o obrigaria a pedir de novo.
//!
//! A mesma resolucao vale para `read_file` **dentro de um `batch`** (F7.21): os
//! argumentos do item sao reescritos ali mesmo, sem tocar na ordem das ondas. Item
//! que declara `depends_on` fica de fora de proposito - ele pode ser lido depois de
//! uma escrita da mesma leva, e ampliar a faixa ali entregaria a versao antiga.
//!
//! Zero LLM: a decisao e funcao dos argumentos e do indice em memoria.

use rex_budget::compaction::index_calls;
use rex_budget::summary::resolve_range;
use rex_core::message::{Message, Role, ToolCall};
use rex_core::structure::{
    expand_range, keys_of, read_keys_indexed, with_entry_range, QueryAnswer, QueryKey,
};
use rex_index::index::Index;

/// Faixa ampliada de uma releitura: argumentos prontos + o que foi pedido antes.
#[derive(Debug, Clone)]
pub struct Widen {
    /// Argumentos da chamada com `offset`/`limit` reescritos para o simbolo inteiro.
    pub args: serde_json::Value,
    pub from: u32,
    pub to: u32,
    /// Comeco pedido pelo modelo.
    pub pedido_from: u32,
    /// Fim pedido pelo modelo (`None` = sem `limit`, ia ate o fim do arquivo).
    pub pedido_to: Option<u32>,
}

impl Widen {
    /// Linhas a mais entregues na ampliacao.
    ///
    /// Zero quando a faixa pedida nao tinha fim explicito: sem `limit` a chamada ja
    /// ia ate o fim do arquivo, entao nao ha "linha a mais" a contabilizar.
    pub fn extra_lines(&self) -> u32 {
        let Some(pedido_to) = self.pedido_to else {
            return 0;
        };
        let antes = pedido_to.saturating_sub(self.pedido_from).saturating_add(1);
        let depois = self.to.saturating_sub(self.from).saturating_add(1);
        depois.saturating_sub(antes)
    }
}

/// `call` repete (mesma ferramenta, mesmos argumentos) uma chamada cujo resultado foi
/// estigado pela compactacao? Devolve a faixa que ela pediu.
///
/// Regras:
/// - so `read_file`/`read_files` tem faixa (via [`keys_of`]);
/// - a comparacao de argumentos e a canonica de [`resolve_range`] - ordem de chaves
///   nao conta;
/// - a chamada original precisa estar entre as `tool` com `compacted == true`: se o
///   resultado ainda esta vivo, quem barra a releitura e o gate de cobertura, nao
///   esta funcao.
pub fn matched(messages: &[Message], call: &ToolCall) -> Option<QueryKey> {
    let keys = keys_of(&call.name, &call.args);
    let base = keys.into_iter().next()?;
    let calls = index_calls(messages);
    for msg in messages {
        if msg.role != Role::Tool || !msg.compacted {
            continue;
        }
        let Some(id) = msg.tool_call_id.as_deref() else {
            continue;
        };
        let Some((prev_name, prev_args)) = calls.get(id) else {
            continue;
        };
        if let Some(v) = resolve_range(prev_name, prev_args, &call.name, &call.args) {
            return Some(QueryKey::from_vec(&base.path, &v));
        }
    }
    None
}

/// Pergunta ao indice e amplia a faixa ate o simbolo inteiro.
///
/// `None` = o indice nao conhece o arquivo, ou nada estava cortado (a faixa pedida
/// ja e a faixa certa, e a releitura segue normal).
pub fn widen(index: &Index, key: &QueryKey) -> Option<(u32, u32)> {
    let ans = rex_index::structure::answer(index, key);
    expand_range(key, &ans)
}

/// Nucleo comum: reconhece a releitura e devolve os argumentos ja ampliados.
///
/// `ask` e o indice por tras de uma funcao - em producao e o `IndexHandle` sob lock,
/// nos testes e uma resposta fixa (nao precisa de arquivo em disco).
fn widen_from(
    messages: &[Message],
    name: &str,
    args: &serde_json::Value,
    ask: &dyn Fn(&QueryKey) -> QueryAnswer,
) -> Option<Widen> {
    let sonda = ToolCall {
        id: String::new(),
        name: name.to_string(),
        args: args.clone(),
    };
    let key = matched(messages, &sonda)?;
    let ans = ask(&key);
    let (from, to) = expand_range(&key, &ans)?;
    let mut out = args.clone();
    let obj = out.as_object_mut()?;
    obj.insert("offset".into(), serde_json::Value::from(from));
    obj.insert(
        "limit".into(),
        serde_json::Value::from(to.saturating_sub(from).saturating_add(1)),
    );
    Some(Widen {
        args: out,
        from,
        to,
        pedido_from: key.from,
        pedido_to: key.to,
    })
}

/// Releitura de uma chamada de topo (`read_file` direto).
pub fn widen_call(
    messages: &[Message],
    call: &ToolCall,
    ask: &dyn Fn(&QueryKey) -> QueryAnswer,
) -> Option<Widen> {
    widen_from(messages, &call.name, &call.args, ask)
}

/// Releitura de `read_file` **dentro de um `batch`** (F7.21, ADR-038).
///
/// Reescreve o `args` de cada item que (a) e `read_file`, (b) nao declara
/// `depends_on` e (c) repete os argumentos de uma leitura estigada. O resto do batch
/// fica exatamente como veio: ids, ordem, ondas e os demais itens nao sao tocados.
///
/// Devolve `(args_novos, quantos, linhas_a_mais)`. `quantos == 0` => os argumentos
/// originais voltam intactos e o batch roda como sempre rodou.
pub fn widen_batch(
    messages: &[Message],
    args: &serde_json::Value,
    ask: &dyn Fn(&QueryKey) -> QueryAnswer,
) -> (serde_json::Value, u32, u32) {
    let Some(calls) = args.get("calls").and_then(|v| v.as_array()) else {
        return (args.clone(), 0, 0);
    };
    let sujos = ids_sujos(calls);
    let mut novos: Vec<serde_json::Value> = Vec::with_capacity(calls.len());
    let mut quantos = 0u32;
    let mut extra = 0u32;
    for item in calls {
        let tool = item.get("tool").and_then(|v| v.as_str()).unwrap_or("");
        let item_args = item
            .get("args")
            .cloned()
            .unwrap_or_else(|| serde_json::json!({}));
        if !depende_de_escrita(item, &sujos) {
            // `read_file`: um arquivo, uma faixa. `read_files`: uma faixa por entrada
            // (F7.24, ADR-041) - cada entrada e ampliada no lugar dela em `paths`.
            let (novos_args, q, linhas) = match tool {
                "read_file" => match widen_from(messages, tool, &item_args, ask) {
                    Some(w) => {
                        // Contabiliza antes de mover `w.args` para dentro do item.
                        let linhas = w.extra_lines();
                        (w.args, 1, linhas)
                    }
                    None => (item_args.clone(), 0, 0),
                },
                "read_files" => widen_read_files(messages, &item_args, ask),
                _ => (item_args.clone(), 0, 0),
            };
            if q > 0 {
                let mut it = item.clone();
                if let Some(o) = it.as_object_mut() {
                    o.insert("args".into(), novos_args);
                }
                quantos += q;
                extra = extra.saturating_add(linhas);
                novos.push(it);
                continue;
            }
        }
        novos.push(item.clone());
    }
    if quantos == 0 {
        return (args.clone(), 0, 0);
    }
    let mut out = args.clone();
    if let Some(o) = out.as_object_mut() {
        o.insert("calls".into(), serde_json::Value::Array(novos));
    }
    (out, quantos, extra)
}

/// Ferramentas que **nao** alteram o disco (allowlist, ADR-042).
///
/// Ferramenta fora desta lista e tratada como escritora: o conservadorismo e para o
/// lado de nao ampliar (ampliar com faixa velha e pior que nao ampliar).
const NAO_ESCREVE: [&str; 7] = [
    "list_files",
    "read_file",
    "read_files",
    "search_text",
    "send_message",
    "read_messages",
    "web_fetch",
];

/// Ids dos itens do batch que podem mudar o disco (`write_file`, `edit_file`,
/// `run_command`, ferramenta desconhecida) e de quem depende deles.
///
/// Espelha a regra de id default do `batch` (sem `id`, o proprio indice vira id).
/// Fechado por transitividade: item que espera por outro que espera por uma escrita
/// roda depois dela, entao tambem le disco novo (ADR-042).
fn ids_sujos(calls: &[serde_json::Value]) -> std::collections::BTreeSet<String> {
    let mut out = std::collections::BTreeSet::new();
    for (index, item) in calls.iter().enumerate() {
        let tool = item.get("tool").and_then(|v| v.as_str()).unwrap_or("");
        if NAO_ESCREVE.contains(&tool) {
            continue;
        }
        out.insert(id_de(item, index));
    }
    // Fecho transitivo: quem depende de sujo tambem e sujo.
    loop {
        let antes = out.len();
        for (index, item) in calls.iter().enumerate() {
            let deps: Vec<&str> = item
                .get("depends_on")
                .and_then(|v| v.as_array())
                .map(|a| a.iter().filter_map(|d| d.as_str()).collect())
                .unwrap_or_default();
            if deps.iter().any(|d| out.contains(*d)) {
                out.insert(id_de(item, index));
            }
        }
        if out.len() == antes {
            break;
        }
    }
    out
}

/// Id do item como o `batch` o enxerga (sem `id`, o indice vira id).
fn id_de(item: &serde_json::Value, index: usize) -> String {
    item.get("id")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .unwrap_or_else(|| index.to_string())
}

/// O item **pode** ler depois de uma escrita da mesma leva? (F7.25, ADR-042)
///
/// Antes qualquer `depends_on` barrava a ampliacao. Agora so barra quando a
/// dependencia (em qualquer nivel) pode ter mudado o disco - item que espera por
/// `list_files`/`search_text` le exatamente o que leria sem a dependencia, entao a
/// faixa do indice continua valendo.
fn depende_de_escrita(
    item: &serde_json::Value,
    sujos: &std::collections::BTreeSet<String>,
) -> bool {
    item.get("depends_on")
        .and_then(|v| v.as_array())
        .map(|deps| {
            deps.iter()
                .filter_map(|d| d.as_str())
                .any(|d| sujos.contains(d))
        })
        .unwrap_or(false)
}

/// A chamada repete os argumentos de uma chamada **estigada**? (F7.24)
///
/// Versao sem [`resolve_range`] (que so conhece `read_file`): a regra e a mesma de
/// ADR-037 - mesma ferramenta e mesmos argumentos (chave canonica, ordem nao conta).
fn repetida(messages: &[Message], name: &str, args: &serde_json::Value) -> bool {
    let calls = index_calls(messages);
    for msg in messages {
        if msg.role != Role::Tool || !msg.compacted {
            continue;
        }
        let Some(id) = msg.tool_call_id.as_deref() else {
            continue;
        };
        let Some((prev_name, prev_args)) = calls.get(id) else {
            continue;
        };
        if prev_name.as_str() == name && prev_args == args {
            return true;
        }
    }
    false
}

/// Releitura de `read_files` cujas faixas foram estigadas (F7.24, ADR-041).
///
/// Cada entrada de `paths` e ampliada **no lugar dela**: entrada string vira objeto
/// `{"path", "offset", "limit"}` (a unica forma de expressar faixa por arquivo) e
/// entrada que ja era objeto ganha `offset`/`limit` proprios. As demais entradas e
/// qualquer outro campo dos argumentos ficam como vieram.
///
/// Devolve `(args, entradas_ampliadas, linhas_a_mais)`. Zero entradas => os argumentos
/// originais voltam intactos.
pub fn widen_read_files(
    messages: &[Message],
    args: &serde_json::Value,
    ask: &dyn Fn(&QueryKey) -> QueryAnswer,
) -> (serde_json::Value, u32, u32) {
    if !repetida(messages, "read_files", args) {
        return (args.clone(), 0, 0);
    }
    let mut out = args.clone();
    let mut quantos = 0u32;
    let mut extra = 0u32;
    for (pos, key) in read_keys_indexed(args) {
        let ans = ask(&key);
        let Some((from, to)) = expand_range(&key, &ans) else {
            continue;
        };
        let Some(novo) = with_entry_range(&out, pos, from, to) else {
            continue;
        };
        out = novo;
        quantos += 1;
        // `read_files` sempre fecha a faixa (ADR-040), entao "linhas a mais" e a
        // diferenca entre o que a entrada pedia e o que ela passa a pedir.
        let antes = key
            .to
            .unwrap_or(to)
            .saturating_sub(key.from)
            .saturating_add(1);
        let depois = to.saturating_sub(from).saturating_add(1);
        extra = extra.saturating_add(depois.saturating_sub(antes));
    }
    if quantos == 0 {
        return (args.clone(), 0, 0);
    }
    (out, quantos, extra)
}

#[cfg(test)]
mod tests {
    use super::*;
    use rex_core::structure::StructSym;

    fn chamada(id: &str, args: serde_json::Value) -> ToolCall {
        ToolCall {
            id: id.into(),
            name: "read_file".into(),
            args,
        }
    }

    /// Conversa com uma chamada de leitura ja estigada pela compactacao.
    fn conversa(com_compactado: bool) -> Vec<Message> {
        let call = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 30}));
        let mut user = Message::assistant(String::new(), vec![call]);
        user.role = Role::Assistant;
        let mut tool = Message::tool("c1", "[resultado compactado]");
        tool.compacted = com_compactado;
        vec![user, tool]
    }

    /// Arquivo de 12 linhas cuja unica funcao (1-12) a faixa 1-8 corta ao meio.
    fn resposta_cortada() -> QueryAnswer {
        QueryAnswer {
            symbols: vec![StructSym {
                name: "longa".into(),
                kind: "function".into(),
                line: 1,
                end_line: 12,
                clipped: true,
                calls_out: 0,
                called_by: 0,
                callees: Vec::new(),
                callers: Vec::new(),
            }],
            total_lines: 12,
            lang: "rust".into(),
        }
    }

    fn ask_cortado() -> impl Fn(&QueryKey) -> QueryAnswer {
        |_| resposta_cortada()
    }

    #[test]
    fn releitura_da_mesma_faixa_e_reconhecida_mesmo_com_chaves_trocadas() {
        let msgs = conversa(true);
        // Mesma chamada, chaves em ordem diferente: e a mesma faixa.
        let repetida = chamada("c2", serde_json::json!({"limit": 30, "path": "src/x.rs"}));
        let key = matched(&msgs, &repetida).expect("reconhece a repeticao");
        assert_eq!(key.path, "src/x.rs");
        assert_eq!((key.from, key.to), (1, Some(30)));
    }

    #[test]
    fn faixa_diferente_nao_e_releitura() {
        let msgs = conversa(true);
        let outra = chamada("c2", serde_json::json!({"path": "src/x.rs", "limit": 10}));
        assert!(
            matched(&msgs, &outra).is_none(),
            "argumento diferente e leitura nova"
        );
    }

    #[test]
    fn resultado_vivo_nao_e_releitura_de_estigado() {
        // Sem `compacted`, quem decide e o gate de cobertura - nao esta funcao.
        let msgs = conversa(false);
        let repetida = chamada("c2", serde_json::json!({"path": "src/x.rs", "limit": 30}));
        assert!(matched(&msgs, &repetida).is_none());
    }

    #[test]
    fn ferramenta_sem_faixa_de_linhas_nunca_casa() {
        let msgs = conversa(true);
        let busca = ToolCall {
            id: "c2".into(),
            name: "search_text".into(),
            args: serde_json::json!({"pattern": "x"}),
        };
        assert!(matched(&msgs, &busca).is_none());
    }

    #[test]
    fn releitura_de_topo_vem_com_a_faixa_ampliada() {
        // Estigado: `limit: 8` na faixa 1-8 de um arquivo cuja funcao vai ate 12.
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 8}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let pedido = chamada("c2", serde_json::json!({"path": "src/x.rs", "limit": 8}));
        let w = widen_call(&msgs, &pedido, &ask_cortado()).expect("amplia");
        assert_eq!((w.from, w.to), (1, 12));
        assert_eq!(w.args.get("offset").and_then(|v| v.as_u64()), Some(1));
        assert_eq!(w.args.get("limit").and_then(|v| v.as_u64()), Some(12));
        // 1-12 em vez de 1-8: quatro linhas a mais.
        assert_eq!(w.extra_lines(), 4, "{w:?}");
    }

    #[test]
    fn faixa_que_ja_cabe_no_simbolo_nao_volta_ampliada() {
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 12}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let pedido = chamada("c2", serde_json::json!({"path": "src/x.rs", "limit": 12}));
        assert!(widen_call(&msgs, &pedido, &ask_cortado()).is_none());
    }

    #[test]
    fn read_file_dentro_do_batch_e_ampliado() {
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 8}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let args = serde_json::json!({"calls": [
            {"id": "a", "tool": "read_file", "args": {"path": "src/x.rs", "limit": 8}},
            {"id": "b", "tool": "list_files", "args": {"path": "src"}}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!((quantos, extra), (1, 4), "{novos}");
        let calls = novos.get("calls").and_then(|v| v.as_array()).unwrap();
        assert_eq!(calls[0]["args"]["offset"], 1);
        assert_eq!(
            calls[0]["args"]["limit"], 12,
            "faixa ampliada ate o fim da funcao"
        );
        assert_eq!(calls[0]["id"], "a", "id preservado");
        // O outro item fica exatamente como veio.
        assert_eq!(calls[1]["tool"], "list_files");
        assert_eq!(calls[1]["args"]["path"], "src");
    }

    #[test]
    fn item_do_batch_com_dependencia_nao_e_reescrito() {
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 8}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let args = serde_json::json!({"calls": [
            {"id": "w", "tool": "write_file", "args": {"path": "src/x.rs", "content": "novo"}},
            {"id": "r", "tool": "read_file", "args": {"path": "src/x.rs", "limit": 8},
             "depends_on": ["w"]}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!(
            (quantos, extra),
            (0, 0),
            "quem depende de escrita nao e ampliado"
        );
        assert_eq!(novos, args, "argumentos intactos quando nada foi reescrito");
    }

    #[test]
    fn item_que_depende_de_leitura_e_ampliado() {
        // F7.25 (ADR-042): a dependencia e `list_files`, que nao muda o disco - a faixa
        // do indice continua valendo e a releitura sai ampliada.
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 8}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let args = serde_json::json!({"calls": [
            {"id": "l", "tool": "list_files", "args": {"path": "src"}},
            {"id": "r", "tool": "read_file", "args": {"path": "src/x.rs", "limit": 8},
             "depends_on": ["l"]}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!(
            (quantos, extra),
            (1, 4),
            "depender de leitura nao barra a ampliacao: {novos}"
        );
        let calls = novos.get("calls").and_then(|v| v.as_array()).unwrap();
        assert_eq!(calls[1]["args"]["limit"], 12, "{novos}");
        assert_eq!(
            calls[1]["depends_on"][0], "l",
            "a dependencia continua no item: {novos}"
        );
    }

    #[test]
    fn dependencia_transitiva_de_escrita_barra_a_ampliacao() {
        // `r` depende de `m`, que depende de `w` (write_file): `r` roda depois da
        // escrita, entao a faixa do indice seria a de antes. Fecho transitivo.
        let mut msgs = conversa(false);
        msgs[0] = {
            let c = chamada("c1", serde_json::json!({"path": "src/x.rs", "limit": 8}));
            let mut m = Message::assistant(String::new(), vec![c]);
            m.role = Role::Assistant;
            m
        };
        msgs[1].compacted = true;

        let args = serde_json::json!({"calls": [
            {"id": "w", "tool": "write_file", "args": {"path": "src/x.rs", "content": "novo"}},
            {"id": "m", "tool": "list_files", "args": {"path": "src"}, "depends_on": ["w"]},
            {"id": "r", "tool": "read_file", "args": {"path": "src/x.rs", "limit": 8},
             "depends_on": ["m"]}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!(
            (quantos, extra),
            (0, 0),
            "cadeia ate uma escrita barra a ampliacao: {novos}"
        );
        assert_eq!(novos, args);
    }

    /// Conversa cuja chamada estigada e um `read_files` (F7.24).
    fn conversa_read_files(com_compactado: bool) -> Vec<Message> {
        let call = ToolCall {
            id: "c1".into(),
            name: "read_files".into(),
            args: serde_json::json!({"paths": ["src/x.rs", "src/y.rs"], "limit": 8}),
        };
        let mut user = Message::assistant(String::new(), vec![call]);
        user.role = Role::Assistant;
        let mut tool = Message::tool("c1", "[resultado compactado]");
        tool.compacted = com_compactado;
        vec![user, tool]
    }

    #[test]
    fn read_files_estigado_e_ampliado_por_entrada() {
        let msgs = conversa_read_files(true);
        let args = serde_json::json!({"paths": ["src/x.rs", "src/y.rs"], "limit": 8});
        let (novos, quantos, extra) = widen_read_files(&msgs, &args, &ask_cortado());
        assert_eq!((quantos, extra), (2, 8), "{novos}");
        let paths = novos.get("paths").and_then(|v| v.as_array()).unwrap();
        // Entrada string virou objeto: e a unica forma de expressar faixa por arquivo.
        assert_eq!(paths[0]["path"], "src/x.rs");
        assert_eq!(paths[0]["offset"], 1);
        assert_eq!(paths[0]["limit"], 12, "ampliada ate o fim do simbolo");
        assert_eq!(paths[1]["path"], "src/y.rs");
        assert_eq!(paths[1]["limit"], 12);
        // A faixa comum do topo fica: quem nao foi ampliado continua usando-a.
        assert_eq!(novos["limit"], 8);
    }

    #[test]
    fn read_files_sem_releitura_estigada_volta_intacto() {
        // Resultado vivo: quem decide e o gate de cobertura, nao esta funcao.
        let msgs = conversa_read_files(false);
        let args = serde_json::json!({"paths": ["src/x.rs"], "limit": 8});
        let (novos, quantos, extra) = widen_read_files(&msgs, &args, &ask_cortado());
        assert_eq!((quantos, extra), (0, 0));
        assert_eq!(novos, args);
        // Argumento diferente: leitura nova, nao releitura.
        let msgs = conversa_read_files(true);
        let outro = serde_json::json!({"paths": ["src/x.rs"], "limit": 5});
        let (_, quantos, _) = widen_read_files(&msgs, &outro, &ask_cortado());
        assert_eq!(quantos, 0);
    }

    #[test]
    fn read_files_dentro_do_batch_tambem_e_ampliado() {
        let msgs = conversa_read_files(true);
        let args = serde_json::json!({"calls": [
            {"id": "a", "tool": "read_files",
             "args": {"paths": ["src/x.rs", "src/y.rs"], "limit": 8}},
            {"id": "b", "tool": "list_files", "args": {"path": "src"}}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!((quantos, extra), (2, 8), "{novos}");
        let calls = novos.get("calls").and_then(|v| v.as_array()).unwrap();
        assert_eq!(calls[0]["args"]["paths"][0]["limit"], 12);
        assert_eq!(calls[0]["args"]["paths"][1]["limit"], 12);
        assert_eq!(calls[0]["args"]["paths"][0]["offset"], 1);
        assert_eq!(calls[1]["tool"], "list_files", "o outro item fica intacto");
    }

    #[test]
    fn batch_sem_releitura_estigada_volta_intacto() {
        let msgs = conversa(true);
        let args = serde_json::json!({"calls": [
            {"id": "a", "tool": "read_file", "args": {"path": "outro.rs", "limit": 8}}
        ]});
        let (novos, quantos, extra) = widen_batch(&msgs, &args, &ask_cortado());
        assert_eq!((quantos, extra), (0, 0));
        assert_eq!(novos, args);
    }
}
