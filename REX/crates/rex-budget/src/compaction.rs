use rex_core::message::{Message, Role};
use rex_core::structure::{keys_of, QueryAnswer, QueryKey};

/// O que a compactacao pergunta ao indice para ancorar por simbolo (ADR-036).
pub trait Structure {
    fn answer(&self, key: &QueryKey) -> QueryAnswer;
}

/// Sem indice disponivel: o stub fica so com as ancoras lexicais (ADR-021).
pub struct NoStructure;

impl Structure for NoStructure {
    fn answer(&self, _key: &QueryKey) -> QueryAnswer {
        QueryAnswer::default()
    }
}

impl<F> Structure for F
where
    F: Fn(&QueryKey) -> QueryAnswer,
{
    fn answer(&self, key: &QueryKey) -> QueryAnswer {
        (self)(key)
    }
}

/// Chamadas do turno indexadas por `tool_call_id`: `(nome, argumentos)`.
///
/// E daqui que sai o resumo `nome(args)` gravado no stub da compactacao. As chaves e
/// os argumentos sao **copiados** (nao emprestados): a compactacao itera `messages`
/// mutavelmente e um emprestimo para dentro do vetor nao sobreviveria ao `&mut`.
pub type Calls = std::collections::BTreeMap<String, (String, serde_json::Value)>;

/// Indexa as `tool_calls` das mensagens `assistant` — a chamada que produziu cada
/// resultado mora ali, nao na mensagem `tool`.
pub fn index_calls(messages: &[Message]) -> Calls {
    let mut out: Calls = std::collections::BTreeMap::new();
    for msg in messages {
        for call in &msg.tool_calls {
            out.insert(call.id.clone(), (call.name.clone(), call.args.clone()));
        }
    }
    out
}

/// Quantos arquivos podem ter resultados pinados na compactacao (F8.4, ADR-047).
///
/// Numeros do harness (`mini_harness/agent/constants.py`): 3 arquivos, 2 resultados
/// por arquivo, e o total de chars pinados e' uma fracao do `context_budget`.
pub const PIN_FILES: usize = 3;
/// Teto de resultados pinados por arquivo (F8.4).
pub const PIN_FILE_RESULTS: usize = 2;
/// Fracao do `context_budget` que os pins podem ocupar (F8.4).
pub const PIN_CHARS_DIVISOR: usize = 8;

/// Chars acima dos quais um argumento de chamada vira marcador (F8.3, ADR-045).
///
/// Um `write_file` de 30 KB no historico era reenviado inteiro em **toda** volta
/// seguinte: o efeito ja esta no disco e no resultado da ferramenta, o texto do
/// argumento e' so peso morto.
pub const ARG_STUB_THRESHOLD: usize = 512;

/// O que uma compactacao fez: quantos resultados estigados e quantas linhas-ancora
/// sobreviveram nos stubs (metrica observavel, ADR-021).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Compaction {
    pub dropped: usize,
    pub anchor_lines: usize,
    /// Linhas estruturais (simbolos do indice, ADR-036).
    pub structural_lines: usize,
    /// Chamadas que tiveram os argumentos trocados por marcador (F8.3).
    pub stub_args_calls: usize,
    /// Chars que deixaram de ser reenviados ao modelo (F8.3).
    pub stub_args_chars: usize,
    /// Resultados preservados por serem a leitura **mais recente** do arquivo (F8.4).
    pub pinned: usize,
    /// Chars liberados so' porque o teto `context_budget` estourou (F8.5).
    pub budget_freed: usize,
}

/// Opcoes da compactacao (F8.3/F8.4/F8.5, ADR-045/047/048).
#[derive(Debug, Clone, Copy, Default)]
pub struct Options {
    /// Indice da 1a mensagem da **volta em curso**: nada dai para frente e' estigado
    /// (resultado nem argumento). O modelo ainda nao viu essa volta.
    pub proteger_desde: Option<usize>,
    /// Teto de chars por argumento; `0` usa [`ARG_STUB_THRESHOLD`].
    pub arg_stub_threshold: usize,
    /// Quantos arquivos podem ter resultados pinados (F8.4). `0` = sem pin.
    pub pin_files: usize,
    /// Teto de resultados pinados por arquivo (F8.4).
    pub pin_file_results: usize,
    /// Teto de chars somados dos resultados pinados (F8.4).
    pub pin_file_chars: usize,
    /// Teto de chars do prompt do turno (F8.5). `0` = sem teto.
    pub context_budget: usize,
}

impl Options {
    fn threshold(&self) -> usize {
        if self.arg_stub_threshold == 0 {
            ARG_STUB_THRESHOLD
        } else {
            self.arg_stub_threshold
        }
    }

    fn protegido(&self, index: usize) -> bool {
        self.proteger_desde.is_some_and(|p| index >= p)
    }
}

/// Chars somados de todas as mensagens do historico (o que vai para o prompt).
pub fn history_chars(messages: &[Message]) -> usize {
    messages
        .iter()
        .map(|m| {
            m.content.chars().count()
                + m.tool_calls
                    .iter()
                    .map(|c| c.args.to_string().chars().count())
                    .sum::<usize>()
        })
        .sum()
}

/// Arquivo que uma chamada leu (primeiro `QueryKey`), ou `None` se nao le arquivo.
fn read_path(name: &str, args: &serde_json::Value) -> Option<String> {
    keys_of(name, args).into_iter().next().map(|k| k.path)
}

/// Escolhe os resultados que **sobrevivem** a compactacao (F8.4, ADR-047).
///
/// Sem isto a compactacao corta por ordem: abrir 3 arquivos novos derruba o arquivo
/// que o modelo estava estudando, ele pede de novo, e o ciclo "compacta -> rele ->
/// compacta" queima voltas. A escolha ordena os arquivos por **linhas entregues no
/// turno** (nao por recencia): o arquivo mais estudado e' o que tem de ficar.
fn pinned_indices(
    messages: &[Message],
    calls: &Calls,
    opts: &Options,
    cap: usize,
) -> Vec<usize> {
    if opts.pin_files == 0 || opts.pin_file_results == 0 || cap == 0 {
        return Vec::new();
    }
    // path -> (linhas entregues, indices das mensagens)
    let mut by_file: std::collections::BTreeMap<String, (usize, Vec<usize>)> =
        std::collections::BTreeMap::new();
    for (index, msg) in messages.iter().enumerate() {
        if msg.role != Role::Tool || msg.compacted || opts.protegido(index) {
            continue;
        }
        let Some((name, args)) = msg.tool_call_id.as_deref().and_then(|id| calls.get(id)) else {
            continue;
        };
        let Some(path) = read_path(name, args) else {
            continue;
        };
        let entry = by_file.entry(path).or_insert((0, Vec::new()));
        entry.0 += msg.content.lines().count();
        entry.1.push(index);
    }
    let mut ranked: Vec<(usize, usize, String, Vec<usize>)> = by_file
        .into_iter()
        // "Arquivo em estudo" e' o que o modelo leu **duas vezes ou mais**: uma leitura
        // unica de faixa curta nao e' estudo, e' um olhar. Pinar um olhar nao protege
        // nada e ainda quebra o caminho do ADR-037 (a releitura so e' ampliada quando o
        // resultado anterior virou stub) — foi exatamente a regressao que este filtro
        // mata. O criterio e' o mesmo do arquivo em estudo (F8.6).
        .filter(|(_, (_, idx))| idx.len() >= 2)
        .map(|(path, (lines, idx))| {
            // Recencia = indice do resultado MAIS NOVO do arquivo. E' o que o modelo
            // tem na cabeca agora: e' esse arquivo que precisa sobreviver.
            let last = idx.last().copied().unwrap_or(0);
            (last, lines, path, idx)
        })
        .collect();
    // Ordem: arquivo lido HA' MAIS TEMPO por ultimo (sai primeiro). Empate no
    // instante da ultima leitura resolve por quem entregou mais linhas (o arquivo
    // mais estudado fica), e depois pelo caminho - sempre deterministico.
    ranked.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.cmp(&a.1)).then_with(|| a.2.cmp(&b.2)));

    let mut out: Vec<usize> = Vec::new();
    let mut chars = 0usize;
    for (_, _, _, indices) in ranked.into_iter().take(opts.pin_files) {
        if out.len() >= cap {
            break;
        }
        let mut taken = 0usize;
        // Os resultados MAIS RECENTES do arquivo sao os que o modelo tem na cabeca.
        for index in indices.into_iter().rev() {
            if taken >= opts.pin_file_results || out.len() >= cap {
                break;
            }
            let size = messages[index].content.chars().count();
            if chars + size > opts.pin_file_chars {
                continue;
            }
            chars += size;
            taken += 1;
            out.push(index);
        }
    }
    out.sort_unstable();
    out
}

/// Ferramentas cujos argumentos **nunca** viram marcador: a releitura resolvida pelo
/// indice (ADR-037) compara os argumentos da chamada estigada com os da nova chamada,
/// entao o `path`/`offset`/`limit` tem de continuar la' - e sao curtos de qualquer forma.
const ARGS_PROTEGIDOS: &[&str] = &["read_file", "read_files", "find_symbols", "read_symbol"];

/// Quantos resultados de ferramenta ainda estão inteiros (não estigados).
pub fn live_tool_results(messages: &[Message]) -> usize {
    messages
        .iter()
        .filter(|m| m.role == Role::Tool && !m.compacted)
        .count()
}

/// Estiga resultados de ferramenta antigos até sobrar `keep_full`.
///
/// Só age quando `live > keep_full + slack`. Cada resultado estigado vira um stub com
/// o resumo da chamada (`nome(args)`) e as **linhas-ancora** do texto (F7.8, ADR-021):
/// o texto inteiro sai, a pista (erro, `arquivo:linha`, `exit=`) fica.
pub fn compact_history(messages: &mut [Message], keep_full: usize, slack: usize) -> Compaction {
    compact_history_with(messages, keep_full, slack, &NoStructure)
}

/// Mesma compactacao, agora consultando o **indice** para ancorar por simbolo: a linha
/// estrutural diz quais simbolos o indice conhece na faixa de linhas entregue
/// (F7.19, ADR-036), entao a releitura pede `offset`/`limit` certo.
pub fn compact_history_with<S: Structure + ?Sized>(
    messages: &mut [Message],
    keep_full: usize,
    slack: usize,
    structure: &S,
) -> Compaction {
    compact_history_opts(
        messages,
        keep_full,
        slack,
        structure,
        Options::default(),
    )
}

/// Compactacao completa (F8.3, ADR-045): resultados antigos + argumentos volumosos.
///
/// Duas coisas acontecem, e as duas **cabem em qualquer indexacao**:
/// 1. resultados de ferramenta antigos viram stub (como antes), sem tocar em nada de
///    `opts.proteger_desde` para frente — a volta em curso ainda nao foi lida pelo modelo;
/// 2. argumentos de chamada enormes (um `write_file` de 30 KB) viram marcador
///    `<N chars omitidos>`: o efeito ja esta no disco e no resultado da ferramenta.
pub fn compact_history_opts<S: Structure + ?Sized>(
    messages: &mut [Message],
    keep_full: usize,
    slack: usize,
    structure: &S,
    opts: Options,
) -> Compaction {
    let mut out = compact_results(messages, keep_full, slack, structure, &opts);
    let (calls, chars) = stub_heavy_args(messages, &opts);
    out.stub_args_calls = calls;
    out.stub_args_chars = chars;
    out
}

/// Passo 1: resultados antigos -> stub.
///
/// So conta e so estiga o que esta **antes** de `opts.proteger_desde`: um resultado da
/// volta em curso ainda nao foi lido pelo modelo, entao estiga-lo seria entregar um
/// stub para quem nunca viu o texto (F8.3, ADR-045).
fn compact_results<S: Structure + ?Sized>(
    messages: &mut [Message],
    keep_full: usize,
    slack: usize,
    structure: &S,
    opts: &Options,
) -> Compaction {
    let trigger = keep_full + slack;
    // O gatilho conta TODO resultado vivo, inclusive os da volta em curso: a janela
    // que o modelo vai receber agora e' do tamanho de todos eles. `proteger_desde`
    // decide so QUEM pode virar stub — se nao sobrar nenhum candidato fora da volta
    // em curso, o laco termina com `dropped < to_drop` e a janela fica um pouco maior
    // por um turno (o que e' o comportamento correto: melhor janela maior que stub
    // para texto que o modelo nunca leu).
    let live = messages
        .iter()
        .filter(|m| m.role == Role::Tool && !m.compacted)
        .count();
    let count_over = live > trigger && live > keep_full;

    // Segunda regua (F8.5, ADR-048): o teto de chars do turno. Antes so havia a regua
    // de QUANTIDADE — 8 resultados de 200 KB passavam sem ninguem reclamar.
    let total_chars = history_chars(messages);
    let excess = if opts.context_budget == 0 || total_chars <= opts.context_budget {
        0
    } else {
        total_chars - opts.context_budget
    };
    if !count_over && excess == 0 {
        return Compaction::default();
    }

    let calls = index_calls(messages);
    // Pins (F8.4, ADR-047): o arquivo que o modelo esta estudando sobrevive.
    //
    // O teto e' `keep_full`: o pin **escolhe quem fica** dentro da cota que ja existia,
    // nunca aumenta a janela. Sem isto, `pin_files x pin_file_results` somava aos
    // `keep_full` e a compactacao deixava de compactar (a janela so crescia).
    let pin_cap = if count_over { keep_full } else { 0 };
    let pinned = pinned_indices(messages, &calls, opts, pin_cap);
    let mut out = Compaction {
        pinned: pinned.len(),
        ..Default::default()
    };

    let to_drop = if count_over { live - keep_full } else { 0 };
    let mut freed = 0usize;

    // Fase 1: candidatos nao pinados, do mais antigo para o mais novo.
    for index in 0..messages.len() {
        if out.dropped >= to_drop && freed >= excess {
            break;
        }
        if opts.protegido(index) || pinned.contains(&index) {
            continue;
        }
        if live - out.dropped <= 1 {
            break; // a janela nunca fica sem nenhum resultado de ferramenta
        }
        let free = stub_at(messages, index, &calls, structure, &mut out);
        if let Some(chars) = free {
            freed += chars;
            out.dropped += 1;
            if out.dropped > to_drop {
                out.budget_freed += chars;
            }
        }
    }

    // Fase 2: o teto continua estourado -> solta os pins (F8.5: o orcamento manda).
    if freed < excess {
        for index in 0..messages.len() {
            if freed >= excess {
                break;
            }
            if opts.protegido(index) || !pinned.contains(&index) {
                continue;
            }
            if live - out.dropped <= 1 {
                break;
            }
            if let Some(chars) = stub_at(messages, index, &calls, structure, &mut out) {
                freed += chars;
                out.dropped += 1;
                out.pinned = out.pinned.saturating_sub(1);
                out.budget_freed += chars;
            }
        }
    }
    out
}

/// Estiga UM resultado de ferramenta, devolvendo quantos chars liberou.
///
/// `None` quando o indice nao aponta para um `role: tool` vivo — quem chama nao
/// precisa saber disso, so segue para o proximo candidato.
fn stub_at<S: Structure + ?Sized>(
    messages: &mut [Message],
    index: usize,
    calls: &Calls,
    structure: &S,
    out: &mut Compaction,
) -> Option<usize> {
    if messages[index].role != Role::Tool || messages[index].compacted {
        return None;
    }
    let chars = messages[index].content.chars().count();
    let lines = crate::summary::anchors(&messages[index].content);
    let found = messages[index]
        .tool_call_id
        .as_deref()
        .and_then(|id| calls.get(id))
        .map(|(n, a)| (n.as_str(), a));
    // Ancora estrutural: so leitura de arquivo tem faixa de linhas.
    let structural: Vec<String> = found
        .map(|(name, args)| {
            keys_of(name, args)
                .iter()
                .filter_map(|k| crate::summary::structural_line(k, &structure.answer(k)))
                .collect()
        })
        .unwrap_or_default();
    let msg = &mut messages[index];
    msg.content = crate::summary::stub(found, chars, &lines, &structural);
    msg.compacted = true;
    out.anchor_lines += lines.len();
    out.structural_lines += structural.len();
    Some(chars)
}

/// Passo 2: argumentos de chamada volumosos viram marcador (F8.3, ADR-045).
///
/// Um `write_file` de 30 KB carrega o conteudo do arquivo **dentro dos argumentos** da
/// chamada, e o historico reenvia isso em toda volta seguinte. O arquivo ja esta no
/// disco e o resultado da ferramenta ja disse o que foi feito: o texto do argumento e'
/// peso morto. Devolve `(chamadas estigadas, chars que deixaram de ser reenviados)`.
///
/// Nao toca em: ferramentas de leitura (`ARGS_PROTEGIDOS` — a releitura resolvida pelo
/// indice compara argumentos, ADR-037) nem qualquer mensagem de `opts.proteger_desde`
/// para frente (a volta em curso ainda nao foi lida pelo modelo).
fn stub_heavy_args(messages: &mut [Message], opts: &Options) -> (usize, usize) {
    let threshold = opts.threshold();
    let mut calls = 0usize;
    let mut freed = 0usize;
    for (index, message) in messages.iter_mut().enumerate() {
        if opts.protegido(index) {
            continue;
        }
        // So os `strings` do JSON interessam: um argumento grande e' sempre texto
        // (`write_file.content`, `edit_file.new_string`, `batch.calls[].args`...).
        let mut local_calls = 0usize;
        let mut local_freed = 0usize;
        for call in message.tool_calls.iter_mut() {
            if ARGS_PROTEGIDOS.contains(&call.name.as_str()) {
                continue;
            }
            let mut changed = false;
            stub_value(&mut call.args, threshold, &mut local_freed, &mut changed);
            if changed {
                local_calls += 1;
            }
        }
        calls += local_calls;
        freed += local_freed;
    }
    (calls, freed)
}

/// Troca, recursivamente, toda string maior que `threshold` por um marcador.
/// Indice da primeira mensagem da **volta em curso** (a ultima `assistant`).
///
/// Nada de `proteger_desde` para frente pode ser estigado: e' o que o modelo ainda
/// nao leu (os resultados das ferramentas que acabaram de rodar) mais o que ele
/// acabou de emitir (a propria `assistant`, com os argumentos das chamadas).
/// Sem nenhuma mensagem `assistant` (turno recem-aberto) devolve `None`.
pub fn current_round_start(messages: &[Message]) -> Option<usize> {
    messages
        .iter()
        .rposition(|m| m.role == Role::Assistant)
}

fn stub_value(
    value: &mut serde_json::Value,
    threshold: usize,
    freed: &mut usize,
    changed: &mut bool,
) {
    match value {
        serde_json::Value::String(s) => {
            let chars = s.chars().count();
            if chars > threshold {
                *freed += chars - MARCADOR_BASE_CHARS;
                *s = format!("<{chars} chars omitidos - ja gravado na execucao da chamada>");
                *changed = true;
            }
        }
        serde_json::Value::Array(items) => {
            for item in items.iter_mut() {
                stub_value(item, threshold, freed, changed);
            }
        }
        serde_json::Value::Object(map) => {
            for (_, item) in map.iter_mut() {
                stub_value(item, threshold, freed, changed);
            }
        }
        _ => {}
    }
}

/// Tamanho aproximado do marcador (para a metrica de economia nao mentir).
const MARCADOR_BASE_CHARS: usize = 57;

#[cfg(test)]
mod tests {
    use super::*;

    fn history(n: usize) -> Vec<Message> {
        let mut v = vec![Message::system("sys"), Message::user("pedido")];
        for i in 0..n {
            v.push(Message::assistant(String::new(), Vec::new()));
            v.push(Message::tool(
                format!("c{i}"),
                format!("resultado {i} ").repeat(10),
            ));
        }
        v
    }

    #[test]
    fn abaixo_do_gatilho_nao_compacta() {
        let mut h = history(16);
        assert_eq!(compact_history(&mut h, 8, 8).dropped, 0);
        assert_eq!(live_tool_results(&h), 16);
    }

    #[test]
    fn acima_do_gatilho_sobra_keep_full() {
        let mut h = history(17);
        assert_eq!(compact_history(&mut h, 8, 8).dropped, 9);
        assert_eq!(live_tool_results(&h), 8);
        assert_eq!(compact_history(&mut h, 8, 8).dropped, 0);
    }

    #[test]
    fn resultado_compactado_avisa_que_existiu() {
        let mut h = history(20);
        compact_history(&mut h, 8, 8);
        let stubbed = h
            .iter()
            .find(|m| m.role == Role::Tool && m.compacted)
            .unwrap();
        assert!(stubbed.content.contains("compactado"));
        assert!(stubbed.tool_call_id.is_some());
    }

    /// O stub herda a chamada (`nome(args)`): o modelo sabe *de onde* veio o resultado.
    #[test]
    fn stub_herda_nome_e_argumentos_da_chamada() {
        // A busca e a chamada MAIS ANTIGA: a compactacao estiga do inicio para o fim,
        // entao e ela que tem de virar stub (o resultado mais novo fica vivo).
        let mut h = vec![Message::system("sys"), Message::user("pedido")];
        let args = serde_json::json!({"pattern": "retry_after", "path": "crates"});
        let call = rex_core::ToolCall {
            id: "busca1".to_string(),
            name: "search_text".to_string(),
            args: args.clone(),
        };
        h.push(Message::assistant(String::new(), vec![call]));
        h.push(Message::tool(
            "busca1",
            "crates/rex-llm/src/retry.rs:12: let retry_after = 5;\n".repeat(4),
        ));
        for i in 0..16 {
            h.push(Message::assistant(String::new(), Vec::new()));
            h.push(Message::tool(
                format!("c{i}"),
                format!("resultado {i} ").repeat(10),
            ));
        }

        let comp = compact_history(&mut h, 8, 8);
        assert!(comp.dropped > 0, "{comp:?}");
        assert!(comp.anchor_lines > 0, "ancoras tem de sobreviver: {comp:?}");

        let stubbed = h
            .iter()
            .find(|m| m.role == Role::Tool && m.tool_call_id.as_deref() == Some("busca1"))
            .unwrap();
        assert!(stubbed.compacted);
        assert!(
            stubbed.content.contains("search_text(") && stubbed.content.contains("retry_after"),
            "o stub tem de carregar a chamada: {}",
            stubbed.content
        );
        assert!(
            stubbed.content.contains("crates/rex-llm/src/retry.rs:12:"),
            "a linha-ancora tem de sobreviver: {}",
            stubbed.content
        );
    }

    // --- F8.3 (ADR-045): argumentos volumosos e a volta em curso protegida ----

    /// Um `write_file` de 30 KB reenviado em toda volta e' o maior desperdicio do
    /// historico: o efeito ja esta no disco e no resultado da ferramenta.
    fn history_com_write(content_chars: usize) -> Vec<Message> {
        let mut h = vec![Message::system("sys"), Message::user("pedido")];
        let call = rex_core::ToolCall {
            id: "w1".to_string(),
            name: "write_file".to_string(),
            args: serde_json::json!({
                "path": "src/big.rs",
                "content": "x".repeat(content_chars),
            }),
        };
        h.push(Message::assistant(String::new(), vec![call]));
        h.push(Message::tool("w1", "gravado: src/big.rs (30000 chars)"));
        for i in 0..16 {
            h.push(Message::assistant(String::new(), Vec::new()));
            h.push(Message::tool(
                format!("c{i}"),
                format!("resultado {i} ").repeat(10),
            ));
        }
        h
    }

    #[test]
    fn argumento_enorme_vira_marcador_e_conta_o_que_liberou() {
        let mut h = history_com_write(30_000);
        let comp = compact_history_opts(&mut h, 8, 8, &NoStructure, Options::default());
        assert_eq!(comp.stub_args_calls, 1, "{comp:?}");
        assert!(comp.stub_args_chars > 29_000, "{comp:?}");

        let args = h
            .iter()
            .flat_map(|m| m.tool_calls.iter())
            .find(|c| c.id == "w1")
            .expect("chamada preservada")
            .args
            .clone();
        let content = args["content"].as_str().expect("string");
        assert!(content.contains("chars omitidos"), "{content}");
        assert!(content.chars().count() < 200, "{content}");
        // O caminho continua la': o modelo sabe QUAL arquivo foi escrito.
        assert_eq!(args["path"], serde_json::json!("src/big.rs"));
    }

    #[test]
    fn argumento_pequeno_nao_e_tocado() {
        let mut h = history_com_write(40);
        let comp = compact_history_opts(&mut h, 8, 8, &NoStructure, Options::default());
        assert_eq!(comp.stub_args_calls, 0, "{comp:?}");
        let args = h
            .iter()
            .flat_map(|m| m.tool_calls.iter())
            .find(|c| c.id == "w1")
            .unwrap()
            .args
            .clone();
        assert_eq!(args["content"].as_str().unwrap().chars().count(), 40);
    }

    /// `read_file`/`read_files`/`find_symbols`/`read_symbol` nunca perdem os
    /// argumentos: a releitura resolvida pelo indice compara argumentos (ADR-037).
    #[test]
    fn ferramenta_de_leitura_nunca_tem_argumento_estigado() {
        let mut h = vec![Message::system("sys"), Message::user("pedido")];
        // `pattern` gigante numa busca: ainda assim e' ferramenta de leitura.
        h.push(Message::assistant(
            String::new(),
            vec![rex_core::ToolCall {
                id: "s1".to_string(),
                name: "find_symbols".to_string(),
                args: serde_json::json!({"term": "x".repeat(2000)}),
            }],
        ));
        h.push(Message::tool("s1", "achou: 0"));
        let comp = compact_history_opts(&mut h, 8, 8, &NoStructure, Options::default());
        assert_eq!(comp.stub_args_calls, 0, "{comp:?}");
        let args = h
            .iter()
            .flat_map(|m| m.tool_calls.iter())
            .find(|c| c.id == "s1")
            .unwrap()
            .args
            .clone();
        assert_eq!(args["term"].as_str().unwrap().chars().count(), 2000);
    }

    /// A volta em curso (da ultima `assistant` para frente) nao e' tocada: o modelo
    /// ainda nao leu aquele resultado nem os argumentos que acabou de emitir.
    #[test]
    fn volta_em_curso_fica_inteira() {
        // Historico com 16 voltas JA FECHADAS e o `write_file` gigante na volta de
        // agora (a ultima `assistant`): e' exatamente o caso que a protecao existe
        // para cobrir.
        let mut h = history(16);
        let call = rex_core::ToolCall {
            id: "w1".to_string(),
            name: "write_file".to_string(),
            args: serde_json::json!({
                "path": "src/big.rs",
                "content": "x".repeat(30_000),
            }),
        };
        h.push(Message::assistant(String::new(), vec![call]));
        h.push(Message::tool("w1", "gravado: src/big.rs (30000 chars)"));

        let inicio = current_round_start(&h).expect("ha assistant");
        let comp = compact_history_opts(
            &mut h,
            8,
            8,
            &NoStructure,
            Options {
                proteger_desde: Some(inicio),
                ..Options::default()
            },
        );
        assert_eq!(comp.stub_args_calls, 0, "{comp:?}");
        let args = h
            .iter()
            .flat_map(|m| m.tool_calls.iter())
            .find(|c| c.id == "w1")
            .unwrap()
            .args
            .clone();
        assert_eq!(args["content"].as_str().unwrap().chars().count(), 30_000);

        // O resultado da volta em curso tambem fica inteiro (nem stub de resultado).
        let resultado = h
            .iter()
            .find(|m| m.tool_call_id.as_deref() == Some("w1"))
            .unwrap();
        assert!(!resultado.compacted, "{}", resultado.content);
    }

    /// Sem `proteger_desde` o MESMO historico estiga o argumento: a protecao e' que
    /// faz a diferenca (nao um historico que nunca dispararia a regra).
    #[test]
    fn sem_protecao_o_argumento_da_volta_corrente_e_estigado() {
        let mut h = history(16);
        let call = rex_core::ToolCall {
            id: "w1".to_string(),
            name: "write_file".to_string(),
            args: serde_json::json!({
                "path": "src/big.rs",
                "content": "x".repeat(30_000),
            }),
        };
        h.push(Message::assistant(String::new(), vec![call]));
        h.push(Message::tool("w1", "gravado: src/big.rs (30000 chars)"));

        let comp = compact_history_opts(&mut h, 8, 8, &NoStructure, Options::default());
        assert_eq!(comp.stub_args_calls, 1, "{comp:?}");
        assert!(comp.stub_args_chars > 20_000, "{comp:?}");
    }

    /// `current_round_start` aponta para a ultima `assistant`, ou `None` se nao ha.
    #[test]
    fn current_round_start_aponta_a_ultima_assistant() {
        assert_eq!(current_round_start(&[Message::system("s")]), None);
        let h = vec![
            Message::system("s"),
            Message::assistant(String::new(), Vec::new()),
            Message::tool("c0", "r0"),
            Message::assistant("pensando", Vec::new()),
            Message::tool("c1", "r1"),
        ];
        assert_eq!(current_round_start(&h), Some(3));
    }

    // --- F8.4 (ADR-047): pin do arquivo em estudo -----------------------------

    /// Historico com `n` leituras de `src/a.rs` (faixas distintas) e `m` de outros
    /// arquivos, cada resultado com `chars` caracteres.
    fn history_pin(n_a: usize, others: &[&str], chars: usize) -> Vec<Message> {
        let mut h = vec![Message::system("sys"), Message::user("pedido")];
        let mut push = |id: &str, path: &str, offset: u32| {
            let call = rex_core::ToolCall {
                id: id.to_string(),
                name: "read_file".to_string(),
                args: serde_json::json!({"path": path, "offset": offset, "limit": 20}),
            };
            h.push(Message::assistant(String::new(), vec![call]));
            h.push(Message::tool(id, format!("x{id} ").repeat(chars / 4)));
        };
        for i in 0..n_a {
            push(&format!("a{i}"), "src/a.rs", 1 + (i as u32) * 20);
        }
        for (i, path) in others.iter().enumerate() {
            push(&format!("o{i}"), path, 1);
        }
        h
    }

    fn opts_pin() -> Options {
        Options {
            pin_files: PIN_FILES,
            pin_file_results: PIN_FILE_RESULTS,
            pin_file_chars: 4_000,
            ..Options::default()
        }
    }

    /// O arquivo lido 2+ vezes sobrevive a compactacao; o lido uma vez, nao.
    #[test]
    fn arquivo_em_estudo_sobrevive_a_compactacao() {
        let mut h = history_pin(2, &["src/b.rs", "src/c.rs", "src/d.rs", "src/e.rs"], 400);
        let comp = compact_history_opts(&mut h, 2, 0, &NoStructure, opts_pin());

        let vivo = |id: &str| {
            h.iter()
                .find(|m| m.tool_call_id.as_deref() == Some(id))
                .map(|m| !m.compacted)
                .unwrap_or(false)
        };
        // As 2 leituras de `a.rs` foram preservadas...
        assert!(comp.pinned >= 2, "pinados: {comp:?}");
        assert!(vivo("a0") && vivo("a1"), "a.rs tem de sobreviver: {comp:?}");
        // ... e a compactacao ainda aconteceu (a janela nao cresceu).
        assert!(comp.dropped > 0, "{comp:?}");
        // Leitura unica nao e' estudo: nao ganha pin.
        assert!(!vivo("o0"), "src/b.rs (1 leitura) nao pode ser pinado: {comp:?}");
    }

    /// O pin **escolhe** quem fica dentro de `keep_full`: nunca aumenta a janela.
    #[test]
    fn pin_nao_aumenta_a_janela() {
        let mut h = history_pin(6, &[], 200);
        let comp = compact_history_opts(&mut h, 2, 0, &NoStructure, opts_pin());
        assert_eq!(
            live_tool_results(&h),
            2,
            "a janela continua `keep_full`: {comp:?}"
        );
        assert!(comp.pinned > 0, "{comp:?}");
    }

    // --- F8.5 (ADR-048): teto de chars do turno -------------------------------

    /// Estourar `context_budget` compacta mesmo com poucos resultados vivos.
    #[test]
    fn orcamento_estourado_compacta_antes_do_limite_de_quantidade() {
        // 3 resultados de 4 KB: `keep_full=8` nunca dispararia; o teto de 6 KB sim.
        let mut h = history_pin(3, &[], 4_000);
        let antes = history_chars(&h);
        let opts = Options {
            context_budget: 6_000,
            ..Options::default()
        };
        let comp = compact_history_opts(&mut h, 8, 8, &NoStructure, opts);
        assert!(comp.dropped > 0, "o teto tem de compactar: {comp:?}");
        assert!(
            history_chars(&h) < antes,
            "o historico tem de encolher: {antes} -> {}",
            history_chars(&h)
        );
    }

    /// Sem estourar o teto e sem estourar a quantidade, nada e' tocado.
    #[test]
    fn orcamento_folgado_nao_compacta() {
        let mut h = history_pin(3, &[], 400);
        let opts = Options {
            context_budget: 1_000_000,
            ..Options::default()
        };
        let comp = compact_history_opts(&mut h, 8, 8, &NoStructure, opts);
        assert_eq!(comp.dropped, 0, "{comp:?}");
        assert_eq!(live_tool_results(&h), 3);
    }
}
