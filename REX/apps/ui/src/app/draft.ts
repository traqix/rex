// Rascunho do composer, POR SESSAO.
//
// Trocar de chat nao pode apagar o que a pessoa estava escrevendo. Cada sessao
// guarda o proprio texto nao enviado no `localStorage` — e' preferencia local da
// janela (como o tema e o idioma), nao dado do chassi: nada aqui vem do Rust.
//
// Sessao "nova" (id ausente) tambem tem rascunho: a chave e' `rex-draft-new`,
// que vira do chat quando o Rust devolve o id no primeiro envio.

const PREFIX = "rex-draft-";
/// Teto de seguranca: rascunho e' texto, nao arquivo — 20k chars e' folgado.
const MAX = 20_000;

function key(id: string | null | undefined): string {
  const clean = String(id || "").trim();
  return `${PREFIX}${clean || "new"}`;
}

/// Texto guardado para a sessao (`""` quando nao ha rascunho).
export function readDraft(id: string | null | undefined): string {
  try {
    return localStorage.getItem(key(id)) || "";
  } catch {
    return "";
  }
}

/// Salva (ou limpa, com texto vazio) o rascunho da sessao.
export function writeDraft(id: string | null | undefined, text: string): void {
  try {
    if (!text) localStorage.removeItem(key(id));
    else localStorage.setItem(key(id), text.slice(0, MAX));
  } catch {
    /* sem localStorage: o rascunho vale so para esta janela */
  }
}
