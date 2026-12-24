import { useState } from "react";
import { Icon } from "../components/Icon";
import { Empty, ErrorState, Segmented, VelasPill } from "../components/ui";
import { useResource } from "../lib/api";
import { dateTime, pct } from "../lib/format";
import { uniqueKeys } from "../lib/keys";
import type { Holdeo, Justificacion, Justificaciones, VotoSencillo } from "../lib/typesPorQue";
import "./PorQue.css";

// «Por qué»: cada compra, venta y holdeo explicado en lenguaje sencillo. Solo lectura: los textos los escribe
// product_api/justificaciones.py a partir del diario del motor; aquí solo se pintan.

type Filtro = "todo" | "compra" | "venta" | "mantener" | "no_entra";

const TIPO: Record<Justificacion["tipo"], { label: string; icon: "up" | "down" | "x" }> = {
  compra: { label: "Compra", icon: "up" },
  venta: { label: "Venta", icon: "down" },
  no_entra: { label: "No entró", icon: "x" },
};

const TITULO: Record<Filtro, string> = {
  todo: "Lo que ha hecho y lo que no",
  compra: "Compras",
  venta: "Ventas",
  mantener: "",
  no_entra: "Lo que quiso hacer y no hizo",
};

export function PorQue() {
  const [filtro, setFiltro] = useState<Filtro>("todo");
  const [limite, setLimite] = useState(40);
  const tipo = filtro === "todo" || filtro === "mantener" ? "" : `&tipo=${filtro}`;
  const res = useResource<Justificaciones>(`/justificaciones?limite=${limite}${tipo}`, 20_000);
  const d = res.data;
  const c = d?.conteo;

  const opciones: { value: Filtro; label: string }[] = [
    { value: "todo", label: "Todo" },
    { value: "compra", label: `Compras${c ? ` · ${c.compra}` : ""}` },
    { value: "venta", label: `Ventas${c ? ` · ${c.venta}` : ""}` },
    { value: "mantener", label: `Mantiene${c ? ` · ${c.mantener}` : ""}` },
    { value: "no_entra", label: `No entró${c ? ` · ${c.no_entra}` : ""}` },
  ];

  if (res.error && !d) return <div className="card"><ErrorState error={res.error} onRetry={res.refresh} /></div>;
  if (!d) return <div className="card"><Empty title="Cargando…" /></div>;

  const verHoldeos = filtro === "todo" || filtro === "mantener";
  const verEventos = filtro !== "mantener";
  const claves = uniqueKeys(d.eventos, (e) => [e.at, e.simbolo, e.tipo, e.accion].join("|"));

  return (
    <div className="pq">
      <div className="pq-intro card">
        <div className="pq-intro-icon" aria-hidden="true"><Icon name="info" size={18} /></div>
        <p>
          Aquí el bot cuenta, sin tecnicismos, <strong>por qué compra, por qué vende y por qué mantiene</strong> cada
          posición. Las estrategias votan, el bot calcula la probabilidad y el control de riesgo da el visto bueno:
          nada se hace sin pasar por ahí.
        </p>
      </div>

      <div className="toolbar">
        <Segmented label="Qué ver" value={filtro} options={opciones} onChange={setFiltro} />
        <button className="btn small ghost" style={{ marginLeft: "auto" }} onClick={res.refresh} title="Actualizar">
          <Icon name="refresh" size={13} />
        </button>
      </div>

      {verHoldeos ? (
        <section className="pq-block">
          <h2 className="pq-h">Lo que mantiene ahora</h2>
          {d.mantener.length === 0 ? (
            <div className="card"><Empty icon="posiciones" title="No hay posiciones abiertas">Cuando el bot tenga algo abierto, aquí verás por qué lo sigue teniendo.</Empty></div>
          ) : (
            <div className="pq-holds">
              {d.mantener.map((h) => <HoldCard key={h.simbolo} h={h} />)}
            </div>
          )}
        </section>
      ) : null}

      {verEventos ? (
        <section className="pq-block">
          <h2 className="pq-h">{TITULO[filtro]}</h2>
          {d.eventos.length === 0 ? (
            <div className="card"><Empty icon="diario" title="Nada todavía">Cada operación aparecerá aquí con su explicación en cuanto el bot la haga.</Empty></div>
          ) : (
            <ol className="pq-timeline">
              {d.eventos.map((e, i) => <EventCard key={claves[i]} e={e} />)}
            </ol>
          )}
          {d.total > d.eventos.length ? (
            <div style={{ textAlign: "center", marginTop: 12 }}>
              <button className="btn small" onClick={() => setLimite((n) => n + 40)}>
                Ver más ({d.total - d.eventos.length} más)
              </button>
            </div>
          ) : null}
        </section>
      ) : null}
    </div>
  );
}

function EventCard({ e }: { e: Justificacion }) {
  const [abierto, setAbierto] = useState(false);
  const t = TIPO[e.tipo];
  return (
    <li className={`pq-event pq-${e.tipo}`}>
      <span className="pq-dot" aria-hidden="true"><Icon name={t.icon} size={12} /></span>
      <article className="card pq-card">
        <header className="pq-card-head">
          <span className={`pq-tag pq-tag-${e.tipo}`}>{t.label}</span>
          <span className="pq-symbol">{e.simbolo}</span>
          <span className="pq-action">{e.accion}</span>
          <VelasPill velas={e.velas} />
          <time className="pq-time" dateTime={e.at}>{dateTime(e.at)}</time>
        </header>
        <h3 className="pq-title">{e.titular}</h3>
        <p className="pq-what">{e.que}</p>
        {e.probabilidad !== null ? <Meter value={e.probabilidad} /> : null}
        <ul className="pq-points">
          {e.puntos.map((p) => <li key={p}>{p}</li>)}
        </ul>
        <Votes favor={e.a_favor} contra={e.en_contra} />
        {e.resultado ? (
          <p className={`pq-result ${e.resultado.neto >= 0 ? "good" : "bad"}`}>
            <Icon name={e.resultado.neto >= 0 ? "check" : "x"} size={13} /> {e.resultado.texto}
          </p>
        ) : null}
        <button className="pq-more" onClick={() => setAbierto(!abierto)} aria-expanded={abierto}>
          {abierto ? "Ocultar el detalle técnico" : "Ver el detalle técnico"}
        </button>
        {abierto ? <pre className="pq-tech">{e.detalle_tecnico}</pre> : null}
      </article>
    </li>
  );
}

function HoldCard({ h }: { h: Holdeo }) {
  const [abierto, setAbierto] = useState(false);
  const tone = h.cambio === null ? "" : h.cambio >= 0 ? "good" : "bad";
  return (
    <article className="card pq-card pq-hold">
      <header className="pq-card-head">
        <span className="pq-tag pq-tag-mantener">Mantiene</span>
        <span className="pq-symbol">{h.simbolo}</span>
        <span className="pq-action">{h.lado === "largo" ? "apuesta al alza" : "apuesta a la baja"}</span>
        <VelasPill velas={h.velas} />
        {h.cambio !== null ? <span className={`pq-change ${tone}`}>{pct(h.cambio, 2, true)}</span> : null}
      </header>
      <h3 className="pq-title">{h.titular}</h3>
      <p className="pq-what">{h.que}</p>
      <p className="pq-sub">Por qué sigue dentro</p>
      <ul className="pq-checks">
        {h.por_que_sigue.map((p) => (
          <li key={p}><Icon name="check" size={13} /> <span>{p}</span></li>
        ))}
      </ul>
      <p className="pq-sub">Por qué entró</p>
      <ul className="pq-points">
        {h.puntos.map((p) => <li key={p}>{p}</li>)}
        {h.cambios_recientes.map((p) => <li key={p}>Cambio reciente: {p}.</li>)}
      </ul>
      <Votes favor={h.a_favor} contra={[]} />
      <button className="pq-more" onClick={() => setAbierto(!abierto)} aria-expanded={abierto}>
        {abierto ? "Ocultar cuándo vendería" : "¿Cuándo vendería?"}
      </button>
      {abierto ? (
        <ul className="pq-points">
          {h.cuando_sale.map((p) => <li key={p}>{p}</li>)}
        </ul>
      ) : null}
    </article>
  );
}

function Meter({ value }: { value: number }) {
  const of10 = Math.round(value * 10);
  return (
    <div className="pq-meter" aria-label={`Probabilidad estimada ${pct(value, 0)}`}>
      <div className="pq-meter-dots" aria-hidden="true">
        {Array.from({ length: 10 }, (_, i) => <span key={i} className={i < of10 ? "on" : ""} />)}
      </div>
      <span className="pq-meter-label">Sale bien unas <strong>{of10} de cada 10</strong> veces ({pct(value, 0)})</span>
    </div>
  );
}

function Votes({ favor, contra }: { favor: VotoSencillo[]; contra: VotoSencillo[] }) {
  if (favor.length === 0 && contra.length === 0) return null;
  return (
    <div className="pq-votes">
      {favor.map((v) => <Vote key={`f-${v.estrategia}`} v={v} favor />)}
      {contra.map((v) => <Vote key={`c-${v.estrategia}`} v={v} favor={false} />)}
    </div>
  );
}

function Vote({ v, favor }: { v: VotoSencillo; favor: boolean }) {
  return (
    <div className={`pq-vote ${favor ? "favor" : "contra"}`} title={v.detalle}>
      <span className="pq-vote-name">
        <Icon name={favor ? "check" : "x"} size={11} /> {v.estrategia}
      </span>
      <span className="pq-vote-what">{v.que_mira}</span>
    </div>
  );
}
