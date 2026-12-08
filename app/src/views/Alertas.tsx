import type { ReactNode } from "react";
import { Card, Switch } from "../components/ui";
import { DEFAULT_ALERTS, type AlertSettings } from "../lib/alerts";
import { useSettings } from "../lib/settings";

// Alertas configurables (S7e): avisan con una notificación nativa. Se guardan solo en esta app; no cambian nada
// del motor (ni órdenes ni límites de riesgo).

function Row({
  label,
  hint,
  on,
  onChange,
  children,
}: {
  label: string;
  hint: string;
  on: boolean;
  onChange: (v: boolean) => void;
  children?: ReactNode;
}) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 14, padding: "10px 0", borderTop: "1px solid var(--hairline)" }}>
      <div style={{ flex: 1 }}>
        <strong>{label}</strong>
        <div className="muted" style={{ fontSize: 12.5 }}>{hint}</div>
      </div>
      {on ? children : null}
      <Switch checked={on} onChange={onChange} label={label} />
    </div>
  );
}

function NumberBox({ value, onChange, unit, min, max, step = 1, label }: { value: number; onChange: (v: number) => void; unit: string; min: number; max: number; step?: number; label: string }) {
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
      <input
        className="input"
        type="number"
        aria-label={label}
        style={{ width: 80, height: 30 }}
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => {
          const n = Number(e.target.value);
          if (Number.isFinite(n)) onChange(Math.min(max, Math.max(min, n)));
        }}
      />
      <span className="muted">{unit}</span>
    </span>
  );
}

export function Alertas() {
  const { settings, update } = useSettings();
  const a = settings.alerts;
  const set = (patch: Partial<AlertSettings>) => update({ alerts: { ...a, ...patch } });
  return (
    <Card
      title="Alertas"
      subtitle={
        settings.notifications
          ? "Te avisan con una notificación del sistema. Solo avisan: no cambian nada del motor"
          : "Activa antes las notificaciones de arriba: sin ellas, las alertas solo se ven en el Panel"
      }
      actions={<button className="btn small ghost" onClick={() => update({ alerts: DEFAULT_ALERTS })}>Valores por defecto</button>}
    >
      <Row label="Caída desde el máximo" hint="Cuando la cuenta cae más de este porcentaje desde su máximo" on={a.drawdown.on} onChange={(on) => set({ drawdown: { ...a.drawdown, on } })}>
        <NumberBox label="Porcentaje de caída" value={a.drawdown.pct} min={0.5} max={50} step={0.5} unit="%" onChange={(pct) => set({ drawdown: { ...a.drawdown, pct } })} />
      </Row>
      <Row label="Precio cerca del stop" hint="Cuando una posición está a menos de este porcentaje de su stop" on={a.stop.on} onChange={(on) => set({ stop: { ...a.stop, on } })}>
        <NumberBox label="Porcentaje de distancia al stop" value={a.stop.pct} min={0.1} max={20} step={0.1} unit="%" onChange={(pct) => set({ stop: { ...a.stop, pct } })} />
      </Row>
      <Row label="Vela atrasada" hint="Cuando la última vela de un activo es más vieja de lo que permite la configuración del motor" on={a.staleBars.on} onChange={(on) => set({ staleBars: { on } })} />
      <Row label="Decisión bloqueada por riesgo" hint="Cuando el control de riesgo bloquea una decisión del director" on={a.blocked.on} onChange={(on) => set({ blocked: { on } })} />
      <Row label="Motor sin dar pasos" hint="Con el mercado abierto, cuando pasa este tiempo sin ningún paso del motor" on={a.silent.on} onChange={(on) => set({ silent: { ...a.silent, on } })}>
        <NumberBox label="Minutos sin pasos" value={a.silent.minutes} min={5} max={1440} step={5} unit="min" onChange={(minutes) => set({ silent: { ...a.silent, minutes } })} />
      </Row>
    </Card>
  );
}
