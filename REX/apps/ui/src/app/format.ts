// Helpers de apresentacao do app: nada aqui conhece bridge nem estado.

import type { SessionInfo } from "../types/contract";

/// Assinatura minima de traducao: qualquer `t` do i18next cabe aqui.
///
/// O `TFunction` do i18next tem sobrecargas que nao sao atribuiveis a uma
/// assinatura estreita, entao o adapter aceita o `t` cru via `unknown`.
export type TranslateFn = (key: string, opts?: Record<string, unknown>) => string;

/// Converte o `t` do i18next (com sobrecargas) para a assinatura estreita que
/// os helpers de apresentacao esperam.
export function translate(t: unknown): TranslateFn {
  return t as TranslateFn;
}

/// Iniciais para o avatar: "revisor" -> "RE", "dev local" -> "DL".
export function initials(name: string | null | undefined): string {
  const clean = String(name || "").trim();
  if (!clean) return "??";
  const parts = clean.split(/[\s_.-]+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return clean.slice(0, 2).toUpperCase();
}

/// Numero compacto: 1234 -> 1.2k, 1200000 -> 1.2M.
export function compact(n: number | null | undefined): string {
  const v = Number(n) || 0;
  if (Math.abs(v) < 1000) return String(v);
  if (Math.abs(v) < 1_000_000) return `${(v / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  return `${(v / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
}

/// `HH:MM` local de um instante em ms desde a epoch (0/ausente -> "-").
export function clock(ms: number | null | undefined): string {
  const v = Number(ms) || 0;
  if (!v) return "-";
  const d = new Date(v);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

/// Mesmo dia (local) do agora — decide o separador "hoje" x "antes".
export function isToday(ms: number | null | undefined): boolean {
  const v = Number(ms) || 0;
  if (!v) return false;
  const a = new Date(v);
  const b = new Date();
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  );
}

/// Titulo de um chat: o ultimo pedido, colapsado em uma linha.
export function chatTitle(
  session: SessionInfo | null | undefined,
  fallback: string
): string {
  const raw = String(session?.last_query || "").trim();
  if (!raw) return fallback;
  return raw.length > 72 ? `${raw.slice(0, 71)}…` : raw;
}

/// Rotulo traduzido de um motivo de parada (`completed`, `turn_ceiling`...).
export function stopLabel(
  t: TranslateFn | unknown,
  reason: string | null | undefined
): string {
  if (!reason) return "";
  const key = `app.stop.${reason}`;
  const out = translate(t)(key, { defaultValue: "", reason });
  return out || reason;
}

/// Tom visual de um motivo de parada, ja no vocabulario dos componentes
/// (`Chip`/`Badge` usam `neutral`; o contrato do Rust usa `mute`).
export function stopTone(
  reason: string | null | undefined
): "ok" | "warn" | "neutral" {
  if (!reason) return "neutral";
  if (reason === "completed") return "ok";
  if (reason === "cancelled") return "neutral";
  return "warn";
}
