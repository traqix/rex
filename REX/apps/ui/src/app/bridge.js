// Ponte com a casca Tauri.
//
// Todo acesso ao Rust passa por aqui: os componentes nao conhecem `invoke` nem
// `listen`. Quando a janela roda no navegador (`npm run dev`, sem Tauri), a ponte
// cai no `demo.js` para o front poder ser iterado sem `cargo tauri dev`.
//
// Os nomes dos comandos e dos argumentos sao o contrato com
// `apps/rex-desktop/src/lib.rs` — mexer num lado sem o outro quebra em runtime,
// nao em compilacao.

import { createDemoBridge } from "./demo.js";

/// A tauri emite `turn-event` no comando `run_turn`/`run_team`.
const EVENT = "turn-event";

function tauri() {
  const t = typeof window !== "undefined" ? window.__TAURI__ : null;
  if (t && t.core && t.event) return { invoke: t.core.invoke, listen: t.event.listen };
  return null;
}

/// `true` quando a janela esta dentro do Tauri (comandos reais disponiveis).
export function isDesktop() {
  return tauri() !== null;
}

export function createBridge() {
  const t = tauri();
  if (!t) return createDemoBridge();

  return {
    demo: false,
    info: () => t.invoke("info"),
    indexStatus: () => t.invoke("index_status"),
    doctor: () => t.invoke("doctor"),
    sessions: () => t.invoke("sessions"),
    sessionId: () => t.invoke("session_id"),
    /// `id` ausente = sessao corrente da janela.
    transcript: (id) => t.invoke("session_transcript", { id: id ?? null }),
    /// `id` ausente = sessao nova; com id = escolhe uma existente.
    newSession: (id) => t.invoke("new_session", { id: id ?? null }),
    roster: () => t.invoke("roster"),
    cancelTurn: () => t.invoke("cancel_turn"),
    respondApproval: (id, allow) => t.invoke("respond_approval", { id, allow }),
    runTurn: (query) => t.invoke("run_turn", { query }),
    /// `maxRounds` 0/ausente = teto de seguranca da equipe.
    runTeam: (task, maxRounds, roster) =>
      t.invoke("run_team", { task, maxRounds: maxRounds || 0, roster }),
    /// Assina o stream do turno. Devolve a funcao que cancela a assinatura.
    onEvent: (cb) => {
      const un = t.listen(EVENT, (msg) => cb(msg.payload));
      return () => {
        // `unlisten` e assincrono no Tauri: o erro so interessa em log.
        Promise.resolve(un).then((f) => f && f()).catch(() => {});
      };
    },
  };
}
