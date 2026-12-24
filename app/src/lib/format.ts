// Formato de números y fechas en español (coma decimal, punto de miles). Un solo sitio para toda la app.

const LOCALE = "es-ES";

export function money(value: number | null | undefined, currency = "USD", digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(LOCALE, {
    style: "currency",
    currency,
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    useGrouping: "always",
  }).format(value);
}

export function signedMoney(value: number | null | undefined, currency = "USD"): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const s = money(Math.abs(value), currency);
  return value > 0 ? `+${s}` : value < 0 ? `−${s}` : s;
}


/** Para ejes: 9.500 · 12,5 mil · 1,2 M (sin moneda). */
export function compactNumber(value: number): string {
  return new Intl.NumberFormat(LOCALE, {
    notation: Math.abs(value) >= 10_000 ? "compact" : "standard",
    maximumFractionDigits: Math.abs(value) >= 10_000 ? 1 : 0,
    useGrouping: "always",
  }).format(value);
}

export function num(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat(LOCALE, { maximumFractionDigits: digits, useGrouping: "always" }).format(value);
}

/** «1 operación», «12 operaciones». */
export function count(n: number, one: string, many: string): string {
  return `${num(n, 0)} ${n === 1 ? one : many}`;
}

export function pct(value: number | null | undefined, digits = 1, signed = false): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const s = new Intl.NumberFormat(LOCALE, {
    style: "percent",
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(Math.abs(value));
  if (!signed) return value < 0 ? `−${s}` : s;
  return value > 0 ? `+${s}` : value < 0 ? `−${s}` : s;
}

export function dateTime(iso: string): string {
  return new Intl.DateTimeFormat(LOCALE, {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(iso));
}

export function dateShort(iso: string | Date): string {
  return new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "short" }).format(new Date(iso));
}

export function dateLong(iso: string | Date): string {
  return new Intl.DateTimeFormat(LOCALE, { day: "numeric", month: "short", year: "numeric" }).format(new Date(iso));
}

/** Solo la hora: «15:30». */
export function clock(iso: string | Date): string {
  return new Intl.DateTimeFormat(LOCALE, { hour: "2-digit", minute: "2-digit" }).format(new Date(iso));
}

/** "hace 40 s", "hace 3 min", "hace 2 h", "hace 5 días". */
export function ago(iso: string, now = Date.now()): string {
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 60) return `hace ${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `hace ${m} min`;
  const h = Math.round(m / 60);
  if (h < 48) return `hace ${h} h`;
  return `hace ${Math.round(h / 24)} días`;
}

/** Estado de un programa que vigila la app («en_marcha», «necesita_persona»…), en palabras. */
export function processState(state: string): string {
  return state === "necesita_persona" ? "necesita que lo mires" : state.replace(/_/g, " ");
}

export const ASSET_CLASS: Record<string, string> = {
  stock: "Acción",
  etf: "ETF",
  index: "Índice",
  future: "Futuro",
  crypto: "Cripto",
  forex: "Divisa",
};

export const DIRECTION: Record<string, string> = { long: "Compra", short: "Venta corta", flat: "Fuera" };

export const VERDICT: Record<string, string> = { approve: "Aprobada", reduce: "Reducida", block: "Bloqueada" };

export const HORIZON: Record<string, string> = { short: "Horas–días", medium: "Días–semanas", long: "Semanas–meses" };

/** Velas con las que opera el bot un activo: «15m» → «15 min». */
const FRAME: Record<string, string> = { "15m": "15 min", "30m": "30 min", "1h": "1 hora", "1d": "diario", otro: "Otro" };
export const frameName = (f: string): string => FRAME[f] ?? f;

/** trend_v1 → "Trend · v1"; nombre legible sin inventar nada. */
export function strategyName(id: string): string {
  const m = /^(.*)_v(\d+)$/.exec(id);
  const base = (m ? m[1] : id) ?? id;
  const words = base.replace(/_/g, " ");
  const name = words.charAt(0).toUpperCase() + words.slice(1);
  return m ? `${name} · v${m[2]}` : name;
}
