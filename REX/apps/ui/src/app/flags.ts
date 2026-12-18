import { useCallback, useEffect, useMemo, useState } from "react";

/// Camada de CANARIO (feature flags) do front.
///
/// O porque: evoluir sem "aposta tudo". Cada recurso novo entra atras de uma flag
/// com `rollout` (0..100). O corte e' DETERMINISTICO por aparelho — a mesma
/// janela nunca oscila entre as duas versoes — e o override e' imediato e
/// reversivel, como o config dinamico de um roteador:
///
///   1. `?flags=thread_find:off` na URL   -> efemero, ganha de todos;
///   2. localStorage `rex-flags`          -> persistente (usuario/dev);
///   3. rollout por aparelho              -> o padrao da release;
///   4. `default` da definicao            -> o resto.
///
/// Nada aqui fala com o Rust: flag e' decisao de interface, local e instantanea.

export type FlagId =
  | "shell_tabs_viewbar"
  | "thread_markdown"
  | "thread_find"
  | "thread_day_dividers"
  | "composer_mode_switch";

export interface FlagDef {
  id: FlagId;
  /// Valor para quem esta FORA do rollout.
  default: boolean;
  /// Percentual (0..100) do parque que recebe a feature.
  rollout: number;
  /// Em que versao a flag nasceu (rastro para limpar depois).
  since: string;
}

export const FLAGS: readonly FlagDef[] = [
  { id: "shell_tabs_viewbar", default: true, rollout: 100, since: "0.2" },
  { id: "thread_markdown", default: true, rollout: 100, since: "0.2" },
  { id: "thread_find", default: true, rollout: 100, since: "0.2" },
  { id: "thread_day_dividers", default: true, rollout: 100, since: "0.2" },
  { id: "composer_mode_switch", default: true, rollout: 100, since: "0.2" },
];

const FLAG_KEY = "rex-flags";
const DEVICE_KEY = "rex-device";

/// De onde veio a decisao (aparece no painel de canario: rastro de leitura).
export type FlagSource = "url" | "override" | "rollout";

export interface FlagSnapshot {
  def: FlagDef;
  on: boolean;
  source: FlagSource;
}

/// FNV-1a 32 bits: hash estavel e barato. O mesmo id sempre cai no mesmo bucket,
/// entao o canario e' coorte de verdade (nao sorteio a cada render).
function hash32(text: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h >>> 0;
}

/// Bucket 0..99 do aparelho para uma flag. Puro — testavel sem DOM.
export function bucketOf(deviceId: string, id: string): number {
  return hash32(`${deviceId}:${id}`) % 100;
}

/// Decisao do rollout, sem override. Puro.
export function rolloutValue(def: FlagDef, deviceId: string): boolean {
  if (def.rollout >= 100) return true;
  if (def.rollout <= 0) return def.default;
  return bucketOf(deviceId, def.id) < def.rollout;
}

function safeGet(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function safeSet(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* sem localStorage: a decisao vale so' para esta sessao */
  }
}

/// Id estavel do aparelho. Gerado uma vez; e' a semente do bucket.
export function deviceId(): string {
  const saved = safeGet(DEVICE_KEY);
  if (saved) return saved;
  const fresh = `dev-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  safeSet(DEVICE_KEY, fresh);
  return fresh;
}

type Overrides = Partial<Record<FlagId, boolean>>;

function readOverrides(): Overrides {
  const raw = safeGet(FLAG_KEY);
  if (!raw) return {};
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return {};
    const out: Overrides = {};
    for (const def of FLAGS) {
      const value = (parsed as Record<string, unknown>)[def.id];
      if (typeof value === "boolean") out[def.id] = value;
    }
    return out;
  } catch {
    return {};
  }
}

function writeOverrides(next: Overrides): void {
  safeSet(FLAG_KEY, JSON.stringify(next));
}

/// `?flags=thread_find:off,shell_tabs_viewbar:on` — override efemero, sem
/// escrever nada no disco (util para reproduzir um bug em outra coorte).
export function urlOverrides(search?: string): Overrides {
  const query =
    search ??
    (typeof location !== "undefined" ? location.search : "");
  if (!query || query.length < 2) return {};
  const param = new URLSearchParams(query).get("flags");
  if (!param) return {};
  const out: Overrides = {};
  for (const chunk of param.split(",")) {
    const [rawId, rawValue] = chunk.split(":");
    const id = rawId?.trim() as FlagId;
    if (!FLAGS.some((d) => d.id === id)) continue;
    const value = (rawValue ?? "on").trim().toLowerCase();
    out[id] = value === "on" || value === "true" || value === "1";
  }
  return out;
}

const listeners = new Set<() => void>();

export function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

function notify(): void {
  for (const fn of listeners) fn();
}

/// Retrato completo: cada flag com o valor resolvido e a origem da decisao.
export function snapshot(): FlagSnapshot[] {
  const url = urlOverrides();
  const store = readOverrides();
  const dev = deviceId();
  return FLAGS.map((def) => {
    const fromUrl = url[def.id];
    if (typeof fromUrl === "boolean") return { def, on: fromUrl, source: "url" };
    const fromStore = store[def.id];
    if (typeof fromStore === "boolean") return { def, on: fromStore, source: "override" };
    return { def, on: rolloutValue(def, dev), source: "rollout" };
  });
}

/// Fixa (ou limpa, com `null`) a decisao de uma flag. Vale na hora.
export function setFlag(id: FlagId, value: boolean | null): void {
  const next = { ...readOverrides() };
  if (value === null) delete next[id];
  else next[id] = value;
  writeOverrides(next);
  notify();
}

/// Volta todas as flags ao padrao da release.
export function clearFlags(): void {
  writeOverrides({});
  notify();
}

/// Mapa `id -> on`. Leitura pontual (fora de componente).
export function flagValues(): Record<FlagId, boolean> {
  const out = {} as Record<FlagId, boolean>;
  for (const s of snapshot()) out[s.def.id] = s.on;
  return out;
}

export function isOn(id: FlagId): boolean {
  return snapshot().find((s) => s.def.id === id)?.on ?? false;
}

export interface UseFlags {
  values: Record<FlagId, boolean>;
  list: FlagSnapshot[];
  deviceId: string;
  set: (id: FlagId, value: boolean | null) => void;
  clear: () => void;
}

/// Hook do app: re-renderiza quando qualquer flag muda (override do painel ou
/// outra aba da webview).
export function useFlags(): UseFlags {
  const [list, setList] = useState<FlagSnapshot[]>(() => snapshot());
  useEffect(() => subscribe(() => setList(snapshot())), []);
  const values = useMemo(() => {
    const out = {} as Record<FlagId, boolean>;
    for (const s of list) out[s.def.id] = s.on;
    return out;
  }, [list]);
  const set = useCallback((id: FlagId, value: boolean | null) => setFlag(id, value), []);
  const clear = useCallback(() => clearFlags(), []);
  return { values, list, deviceId: deviceId(), set, clear };
}
