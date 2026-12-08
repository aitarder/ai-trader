import { initials } from "../lib/typesEquipo";

const COLORS = ["var(--series-1)", "var(--series-2)", "var(--good)", "var(--warn)"];

function colorOf(name: string): string {
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return COLORS[h % COLORS.length] ?? "var(--series-1)";
}

/** Círculo con las iniciales de alguien del equipo; el puntito verde marca que está conectado. */
export function Avatar({ name, online = false, size = 28 }: { name: string; online?: boolean; size?: number }) {
  return (
    <span className="avatar" style={{ width: size, height: size, background: colorOf(name), fontSize: size * 0.4 }} title={name} role="img" aria-label={name}>
      {initials(name)}
      {online ? <span className="avatar-dot" /> : null}
    </span>
  );
}
