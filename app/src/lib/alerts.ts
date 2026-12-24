import type { Status } from "./types";
import type { Health } from "./typesFuncional";
import { money, num, pct } from "./format";

// Alertas configurables (S7e). Solo avisan: se guardan en los ajustes de la app y no cambian nada del motor.

export interface AlertSettings {
  drawdown: { on: boolean; pct: number }; // caída desde el máximo por encima de este % (p. ej. 8 = 8 %)
  stop: { on: boolean; pct: number }; // precio a menos de este % del stop
  staleBars: { on: boolean };
  blocked: { on: boolean };
  silent: { on: boolean; minutes: number }; // motor sin dar pasos en este tiempo (con el mercado abierto)
}

export const DEFAULT_ALERTS: AlertSettings = {
  drawdown: { on: true, pct: 8 },
  stop: { on: true, pct: 1.5 },
  staleBars: { on: true },
  blocked: { on: false },
  silent: { on: true, minutes: 30 },
};

/** Mezcla lo guardado con los valores por defecto (por si la app se actualiza y hay alertas nuevas). */
export function mergeAlerts(saved: Partial<AlertSettings> | undefined): AlertSettings {
  return {
    drawdown: { ...DEFAULT_ALERTS.drawdown, ...saved?.drawdown },
    stop: { ...DEFAULT_ALERTS.stop, ...saved?.stop },
    staleBars: { ...DEFAULT_ALERTS.staleBars, ...saved?.staleBars },
    blocked: { ...DEFAULT_ALERTS.blocked, ...saved?.blocked },
    silent: { ...DEFAULT_ALERTS.silent, ...saved?.silent },
  };
}

export interface Alert {
  /** Identifica la condición: mientras siga cumpliéndose no se vuelve a avisar. */
  key: string;
  title: string;
  body: string;
}

/** Distancia del último precio al stop como fracción del precio (largos: precio por encima del stop). */
export function stopDistance(p: { quantity: number; last_price: number; stop: number | null }): number | null {
  if (p.stop === null || p.last_price <= 0) return null;
  return p.quantity >= 0 ? (p.last_price - p.stop) / p.last_price : (p.stop - p.last_price) / p.last_price;
}

/** Condiciones que se cumplen ahora mismo según los ajustes. Función pura: se prueba y se enseña en pantalla. */
export function activeAlerts(cfg: AlertSettings, status: Status | null, health: Health | null): Alert[] {
  const out: Alert[] = [];
  const motor = status?.motor ?? null;
  if (motor && cfg.drawdown.on && motor.drawdown * 100 >= cfg.drawdown.pct) {
    out.push({
      key: "drawdown",
      title: "Caída desde el máximo",
      body: `La cuenta está un ${pct(motor.drawdown, 1)} por debajo de su máximo (${money(motor.peak_equity, "USD", 0)}); tu límite es ${num(cfg.drawdown.pct, 1)} %.`,
    });
  }
  if (motor && cfg.stop.on) {
    for (const p of motor.positions) {
      const d = stopDistance(p);
      if (d !== null && d * 100 <= cfg.stop.pct) {
        out.push({
          key: `stop:${p.symbol}`,
          title: `${p.symbol} cerca del stop`,
          body: `El precio (${money(p.last_price)}) está a un ${pct(Math.max(d, 0), 1)} de su stop (${money(p.stop)}).`,
        });
      }
    }
  }
  if (health && cfg.staleBars.on) {
    // Una sola alerta para todas: si falla la fuente se atrasan a la vez y salían tantas notificaciones como activos.
    const late = health.velas.filter((v) => v.atrasada);
    const [first, ...others] = late;
    if (first && !others.length) {
      out.push({ key: "velas", title: `Vela atrasada: ${first.simbolo}`, body: first.texto });
    } else if (first) {
      const names = late.slice(0, 3).map((v) => v.simbolo).join(", ");
      out.push({
        key: "velas",
        title: `Velas atrasadas: ${late.length} activos`,
        body: `${names}${late.length > 3 ? ` y ${late.length - 3} más` : ""}. Sin velas nuevas el bot no decide nada con ellos.`,
      });
    }
  }
  if (health && cfg.silent.on) {
    const m = health.motor;
    if (m.mercado_abierto !== false && m.minutos_desde_ultimo_paso !== null && m.minutos_desde_ultimo_paso >= cfg.silent.minutes) {
      out.push({
        key: "silencio",
        title: "El motor no da pasos",
        body: `Han pasado ${num(m.minutos_desde_ultimo_paso, 0)} min desde su último paso (tu límite es ${cfg.silent.minutes} min).`,
      });
    }
  }
  return out;
}

/** Decisión bloqueada por el control de riesgo que no se había visto (``seen`` guarda las ya avisadas). */
export function newBlocked(cfg: AlertSettings, health: Health | null, seen: Set<string>): Alert | null {
  const b = health?.ultima_bloqueada;
  if (!cfg.blocked.on || !b) return null;
  const key = `bloqueo:${b.at}:${b.simbolo}`;
  if (seen.has(key)) return null;
  return {
    key,
    title: `Riesgo bloqueó una decisión: ${b.simbolo}`,
    body: b.motivos.join(" · ") || "Sin motivo detallado. Mira el Diario.",
  };
}
