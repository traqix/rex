// Ponte com a casca Tauri.
//
// Todo acesso ao Rust passa por aqui: os componentes nao conhecem `invoke` nem
// `listen`. Quando a janela roda no navegador (`npm run dev`, sem Tauri), a ponte
// cai no `demo` para o front poder ser iterado sem `cargo tauri dev`.
//
// Os nomes dos comandos e dos argumentos sao o contrato com
// `apps/rex-desktop/src/lib.rs` — mexer num lado sem o outro quebra em runtime,
// nao em compilacao. A interface `Bridge` e o unico tipo que o resto do app ve.

import { createDemoBridge } from "./demo";
import type {
  AppInfo,
  Doctor,
  IndexStatus,
  RoleInfo,
  SessionInfo,
  TeamReport,
  Transcript,
  TurnEvent,
  TurnReport,
} from "../types/contract";

/// A tauri emite `turn-event` no comando `run_turn`/`run_team`.
const EVENT = "turn-event";

/// Callback do stream do turno. Recebe sempre um `TurnEvent` completo.
export type TurnListener = (ev: TurnEvent) => void;

/// Superficie da ponte: e' o que `useRex` consome e o que a demo implementa.
///
/// Um metodo por comando do Rust, com os mesmos nomes e os mesmos argumentos.
export interface Bridge {
  /// `true` = dados sinteticos (navegador); `false` = Rust de verdade.
  readonly demo: boolean;

  info(): Promise<AppInfo>;
  indexStatus(): Promise<IndexStatus>;
  doctor(): Promise<Doctor>;
  sessions(): Promise<SessionInfo[]>;
  /// Id da sessao corrente da janela (`null` = nenhuma ainda).
  sessionId(): Promise<string | null>;
  /// `id` ausente = sessao corrente. `null` = o arquivo ainda nao existe.
  transcript(id?: string | null): Promise<Transcript | null>;
  /// `id` ausente = sessao nova; com id = escolhe uma existente.
  newSession(id?: string | null): Promise<string | null>;
  roster(): Promise<RoleInfo[]>;
  cancelTurn(): Promise<unknown>;
  respondApproval(id: string, allow: boolean): Promise<unknown>;
  runTurn(query: string): Promise<TurnReport>;
  /// `maxRounds` 0/ausente = teto de seguranca da equipe.
  runTeam(task: string, maxRounds?: number, roster?: string[]): Promise<TeamReport>;
  /// Assina o stream do turno. Devolve a funcao que cancela a assinatura.
  onEvent(cb: TurnListener): () => void;
}

// --- shell global do Tauri (`withGlobalTauri: true`) ------------------------

/// O que `window.__TAURI__` expoe quando a janela roda dentro da casca.
///
/// Tipado so o que o front usa: `core.invoke` e `event.listen`. O pacote
/// `@tauri-apps/api` nao e' dependencia (o app roda tambem no navegador).
interface TauriCore {
  invoke<T = unknown>(cmd: string, args?: Record<string, unknown>): Promise<T>;
}

interface TauriEvent {
  listen<T = unknown>(
    event: string,
    handler: (msg: { payload: T }) => void
  ): Promise<() => void>;
}

interface TauriGlobal {
  core?: TauriCore;
  event?: TauriEvent;
}

declare global {
  interface Window {
    __TAURI__?: TauriGlobal;
  }
}

interface TauriHandle {
  invoke: TauriCore["invoke"];
  listen: TauriEvent["listen"];
}

function tauri(): TauriHandle | null {
  const t = typeof window !== "undefined" ? window.__TAURI__ : undefined;
  if (!t || !t.core || !t.event) return null;
  if (typeof t.core.invoke !== "function" || typeof t.event.listen !== "function") {
    return null;
  }
  // Os metodos sao destacados do objeto: sem o `bind` um `invoke` que use `this`
  // interno quebraria na primeira chamada.
  return {
    invoke: t.core.invoke.bind(t.core),
    listen: t.event.listen.bind(t.event),
  };
}

/// `true` quando a janela esta dentro do Tauri (comandos reais disponiveis).
export function isDesktop(): boolean {
  return tauri() !== null;
}

export function createBridge(): Bridge {
  const t = tauri();
  if (!t) return createDemoBridge();

  return {
    demo: false,
    info: () => t.invoke<AppInfo>("info"),
    indexStatus: () => t.invoke<IndexStatus>("index_status"),
    doctor: () => t.invoke<Doctor>("doctor"),
    sessions: () => t.invoke<SessionInfo[]>("sessions"),
    sessionId: () => t.invoke<string | null>("session_id"),
    /// `id` ausente = sessao corrente da janela.
    transcript: (id) =>
      t.invoke<Transcript | null>("session_transcript", { id: id ?? null }),
    /// `id` ausente = sessao nova; com id = escolhe uma existente.
    newSession: (id) => t.invoke<string | null>("new_session", { id: id ?? null }),
    roster: () => t.invoke<RoleInfo[]>("roster"),
    cancelTurn: () => t.invoke<unknown>("cancel_turn"),
    respondApproval: (id, allow) =>
      t.invoke<unknown>("respond_approval", { id, allow }),
    runTurn: (query) => t.invoke<TurnReport>("run_turn", { query }),
    runTeam: (task, maxRounds, roster) =>
      t.invoke<TeamReport>("run_team", {
        task,
        maxRounds: maxRounds || 0,
        roster: roster ?? null,
      }),
    onEvent: (cb) => {
      let alive = true;
      let unlisten: (() => void) | null = null;
      // `listen` e' assincrono: se o componente desmontar antes da promessa
      // resolver, o `unlisten` chega tarde e precisa ser chamado na hora.
      const pending = t.listen<TurnEvent>(EVENT, (msg) => cb(msg.payload));
      Promise.resolve(pending)
        .then((f) => {
          if (!alive) {
            f();
            return;
          }
          unlisten = f;
        })
        .catch(() => {
          /* sem stream: a janela continua funcionando, so' sem eventos ao vivo */
        });
      return () => {
        alive = false;
        const f = unlisten;
        unlisten = null;
        // `unlisten` e assincrono no Tauri: o erro so interessa em log.
        if (f) {
          try {
            f();
          } catch (e) {
            /* ignore */
          }
        }
      };
    },
  };
}
