//! Plano de **acao** antecipado (F7.1): o chassi decide o que sera feito *antes* do LLM.
//!
//! A antecipacao de leitura (ADR-002) encurta a leitura; esta encurta a **decisao**:
//! o pedido "crie X", "corrija X" ja chega com alvo resolvido, passos prontos e o
//! comando de teste do projeto. O modelo confirma e manda tudo numa volta (`batch`).
//!
//! Nada aqui executa nada: o plano e texto deterministico, sem rede e sem LLM.

use std::path::Path;

use rex_core::RexConfig;

/// O que o pedido parece querer fazer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Intent {
    Create,
    Edit,
}

impl Intent {
    pub fn label(&self) -> &'static str {
        match self {
            Intent::Create => "criar",
            Intent::Edit => "editar",
        }
    }
}

const CREATE_VERBS: [&str; 12] = [
    "crie",
    "criar",
    "cria",
    "escreva",
    "escrever",
    "gere",
    "gerar",
    "novo",
    "nova",
    "adicione",
    "adicionar",
    "implemente",
];

const EDIT_VERBS: [&str; 12] = [
    "edite", "editar", "corrija", "corrigir", "altere", "alterar", "mude", "mudar", "ajuste",
    "ajustar", "refatore", "conserte",
];

/// Plano pronto para entrar em `messages[0]`.
#[derive(Debug, Clone, Default)]
pub struct ActionPlan {
    pub text: String,
    /// Passos sugeridos, em ordem (texto curto: `write_file notes.md`).
    pub steps: Vec<String>,
    /// Arquivo-alvo resolvido (`None` = o pedido nao nomeia nenhum).
    pub target: Option<String>,
    /// O alvo ja existe no disco?
    pub target_exists: bool,
    pub intent: Option<Intent>,
    pub chars: usize,
}

impl ActionPlan {
    pub fn is_empty(&self) -> bool {
        self.text.trim().is_empty()
    }
}

/// Monta o plano de acao do pedido. Vazio quando nao ha intencao de escrita nem alvo.
pub fn plan_action(cfg: &RexConfig, query: &str) -> ActionPlan {
    let root = cfg.workspace.as_path();
    let intent = detect_intent(query);
    let target = target_from(query, root);

    let Some(intent) = intent else {
        return ActionPlan::default();
    };
    let Some(target) = target else {
        return ActionPlan::default();
    };

    let exists = root.join(&target).is_file();
    let mut steps: Vec<String> = Vec::new();
    let mut out = String::new();

    out.push_str(&format!(
        "\nPLANO DE ACAO SUGERIDO (deterministico, sem LLM): intencao={} alvo={} ({})\n",
        intent.label(),
        target,
        if exists { "ja existe" } else { "novo arquivo" }
    ));

    match intent {
        Intent::Create => {
            steps.push(format!("write_file {target}"));
            out.push_str(&format!(
                " 1. write_file  {{\"path\":\"{}\",\"content\":\"<conteudo>\"}}\n",
                target
            ));
        }
        Intent::Edit if exists => {
            steps.push(format!("edit_file {target}"));
            out.push_str(&format!(
                " 1. edit_file   {{\"path\":\"{}\",\"old_text\":\"<trecho exato>\",\"new_text\":\"<novo>\"}}\n",
                target
            ));
        }
        Intent::Edit => {
            steps.push(format!("write_file {target}"));
            out.push_str(&format!(
                " 1. write_file  {{\"path\":\"{}\",\"content\":\"<conteudo>\"}}  (o alvo nao existe: criar direto)\n",
                target
            ));
        }
    }

    if let Some(cmd) = test_command(root) {
        steps.push(format!("run_command {cmd}"));
        out.push_str(&format!(
            " 2. run_command {{\"command\":\"{cmd}\"}}  (verificacao do projeto)\n"
        ));
    }

    if steps.len() > 1 {
        out.push_str(" 3. os passos sao independentes: mande-os numa unica chamada `batch`\n");
    }
    if exists && matches!(intent, Intent::Edit) {
        out.push_str("    o alvo ja esta no contexto antecipado - nao chame read_file para ele\n");
    }

    ActionPlan {
        chars: out.chars().count(),
        text: out,
        steps,
        target: Some(target),
        target_exists: exists,
        intent: Some(intent),
    }
}

/// Intencao de escrita detectada por verbo (palavra inteira, case-insensitive).
pub fn detect_intent(query: &str) -> Option<Intent> {
    for word in query.split(|c: char| !c.is_alphanumeric()) {
        let w = word.to_lowercase();
        if w.is_empty() {
            continue;
        }
        if CREATE_VERBS.contains(&w.as_str()) {
            return Some(Intent::Create);
        }
        if EDIT_VERBS.contains(&w.as_str()) {
            return Some(Intent::Edit);
        }
    }
    None
}

/// Primeiro token do pedido com cara de caminho de arquivo.
fn target_from(query: &str, root: &Path) -> Option<String> {
    for raw in query.split(|c: char| {
        c.is_whitespace()
            || matches!(
                c,
                ',' | ';' | ':' | '(' | ')' | '[' | ']' | '"' | '\'' | '`'
            )
    }) {
        let t = raw.trim_matches(|c: char| matches!(c, '.' | '!' | '?' | '*'));
        if t.is_empty() || t.contains("://") || t.starts_with('/') {
            continue;
        }
        let t = t.replace('\\', "/");
        let t = t.trim_start_matches("./").to_string();
        if looks_like_path(&t, root) {
            return Some(t);
        }
    }
    None
}

/// `notas.md`, `src/lib.rs`, `pasta/arquivo.txt` - extensao alfanumerica curta no ultimo
/// segmento; ou caminho existente no workspace (pasta citada sem extensao).
fn looks_like_path(t: &str, root: &Path) -> bool {
    let last = t.rsplit('/').next().unwrap_or(t);
    if let Some((base, ext)) = last.rsplit_once('.') {
        if !base.is_empty()
            && !ext.is_empty()
            && ext.len() <= 6
            && ext.chars().all(|c| c.is_ascii_alphanumeric())
        {
            return true;
        }
    }
    root.join(t).exists()
}

/// Comando de verificacao do projeto, por marcador no workspace.
fn test_command(root: &Path) -> Option<String> {
    if root.join("Cargo.toml").is_file() {
        return Some("cargo test --workspace -q".to_string());
    }
    if root.join("package.json").is_file() {
        return Some("npm test".to_string());
    }
    // Go e Java (ADR-033 fechou o AST dessas linguagens; o plano segue o mesmo).
    if root.join("go.mod").is_file() {
        return Some("go test ./...".to_string());
    }
    if root.join("pom.xml").is_file() {
        return Some("mvn -q test".to_string());
    }
    if root.join("build.gradle").is_file() || root.join("build.gradle.kts").is_file() {
        return Some("gradle test".to_string());
    }
    if root.join("pyproject.toml").is_file()
        || root.join("setup.py").is_file()
        || root.join("pytest.ini").is_file()
        || root.join("tests").is_dir()
    {
        return Some("python -m pytest -q".to_string());
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn ws(nome: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("rex-action-{nome}"));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn criar_arquivo_novo_vira_write_file() {
        let dir = ws("create");
        let cfg = RexConfig::new(&dir);
        let plan = plan_action(&cfg, "crie um arquivo notas.md com o resumo");
        assert_eq!(plan.intent, Some(Intent::Create));
        assert_eq!(plan.target.as_deref(), Some("notas.md"));
        assert!(!plan.target_exists);
        assert!(plan.text.contains("write_file"), "{}", plan.text);
        assert!(plan.text.contains("novo arquivo"), "{}", plan.text);
        assert_eq!(plan.steps.len(), 1, "{:?}", plan.steps);
    }

    #[test]
    fn editar_arquivo_existente_vira_edit_file_e_avisa_que_ja_tem_o_conteudo() {
        let dir = ws("edit");
        std::fs::write(dir.join("lib.rs"), "fn um() {}\n").unwrap();
        let cfg = RexConfig::new(&dir);
        let plan = plan_action(&cfg, "corrija lib.rs");
        assert_eq!(plan.intent, Some(Intent::Edit));
        assert_eq!(plan.target.as_deref(), Some("lib.rs"));
        assert!(plan.target_exists);
        assert!(plan.text.contains("edit_file"), "{}", plan.text);
        assert!(plan.text.contains("nao chame read_file"), "{}", plan.text);
    }

    #[test]
    fn editar_arquivo_inexistente_cai_para_write_file() {
        let dir = ws("edit-missing");
        let cfg = RexConfig::new(&dir);
        let plan = plan_action(&cfg, "ajuste src/main.rs");
        // `src/main.rs` tem `/` e extensao: e alvo mesmo nao existindo
        assert_eq!(plan.target.as_deref(), Some("src/main.rs"));
        assert!(!plan.target_exists);
        assert!(plan.text.contains("write_file"), "{}", plan.text);
        assert!(plan.text.contains("nao existe"), "{}", plan.text);
    }

    #[test]
    fn comando_de_teste_vem_do_projeto() {
        let dir = ws("cargo");
        std::fs::write(dir.join("Cargo.toml"), "[package]\nname=\"x\"\n").unwrap();
        let cfg = RexConfig::new(&dir);
        let plan = plan_action(&cfg, "escreva lib.rs");
        assert!(plan.text.contains("cargo test"), "{}", plan.text);
        assert!(
            plan.steps.iter().any(|s| s.contains("cargo test")),
            "{:?}",
            plan.steps
        );
        assert!(plan.text.contains("batch"), "{}", plan.text);

        let py = ws("pytest");
        std::fs::write(py.join("pyproject.toml"), "[project]\n").unwrap();
        let plan = plan_action(&RexConfig::new(&py), "crie mod.py");
        assert!(plan.text.contains("pytest"), "{}", plan.text);
    }

    #[test]
    fn marcadores_de_build_de_go_e_java_viram_comando_de_teste() {
        // ADR-034: o plano segue as linguagens que ja tem AST (ADR-033).
        let go = ws("go");
        std::fs::write(go.join("go.mod"), "module exemplo\n").unwrap();
        let plan = plan_action(&RexConfig::new(&go), "crie main.go");
        assert!(plan.text.contains("go test ./..."), "{}", plan.text);
        assert!(
            plan.steps.iter().any(|s| s.contains("go test")),
            "{:?}",
            plan.steps
        );

        let mvn = ws("maven");
        std::fs::write(mvn.join("pom.xml"), "<project/>\n").unwrap();
        let plan = plan_action(&RexConfig::new(&mvn), "crie App.java");
        assert!(plan.text.contains("mvn -q test"), "{}", plan.text);

        let gradle = ws("gradle");
        std::fs::write(gradle.join("build.gradle.kts"), "").unwrap();
        let plan = plan_action(&RexConfig::new(&gradle), "crie App.kt");
        assert!(plan.text.contains("gradle test"), "{}", plan.text);
    }

    #[test]
    fn pedido_so_de_leitura_nao_gera_plano_de_acao() {
        let dir = ws("read");
        let cfg = RexConfig::new(&dir);
        let plan = plan_action(&cfg, "explique como funciona lib.rs");
        assert!(plan.is_empty(), "{}", plan.text);
        assert!(plan.steps.is_empty());
    }

    #[test]
    fn url_nao_e_confundida_com_alvo() {
        let dir = ws("url");
        let cfg = RexConfig::new(&dir);
        let plan = plan_action(&cfg, "resuma https://example.com/a/b.html");
        assert!(plan.is_empty(), "target={:?}", plan.target);
    }

    #[test]
    fn intencao_por_palavra_inteira() {
        assert_eq!(detect_intent("crie um teste"), Some(Intent::Create));
        assert_eq!(detect_intent("recrie o arquivo"), None, "recrie nao e crie");
        assert_eq!(detect_intent("corrija o bug"), Some(Intent::Edit));
    }
}
