/// `window.__TAURI__` — o global que o Tauri injeta com
/// `"app": { "withGlobalTauri": true }` (apps/rex-desktop/tauri.conf.json).
///
/// So declaramos o que `app/bridge.ts` usa (`core.invoke`, `event.listen`).
/// O resto do app nunca fala com o Tauri direto: passa sempre pela ponte.
/// A declaracao vive aqui (e nao em `vite-env.d.ts`) porque e' contrato de
/// runtime com a casca, nao tipo de ambiente de build.

export {};

export type InvokeArgs = Record<string, unknown>;

/// Assinatura do `invoke` do Tauri 2: um comando por nome, um payload opcional.
export type Invoke = <T = unknown>(cmd: string, args?: InvokeArgs) => Promise<T>;

export interface TauriEventEnvelope<T = unknown> {
  event: string;
  id: number;
  payload: T;
}

/// `listen` devolve a funcao que cancela a assinatura.
export type Listen = <T = unknown>(
  event: string,
  handler: (msg: TauriEventEnvelope<T>) => void
) => Promise<() => void>;

export interface TauriGlobal {
  core?: { invoke?: Invoke };
  event?: { listen?: Listen };
}

declare global {
  interface Window {
    __TAURI__?: TauriGlobal;
  }
}
