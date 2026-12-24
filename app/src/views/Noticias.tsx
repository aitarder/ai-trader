import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorState, Segmented } from "../components/ui";
import { ApiError, CLAUDE_TIMEOUT_MS, useApiClient, useResource } from "../lib/api";
import { ago, count, dateShort } from "../lib/format";
import { abrirEnlace } from "../lib/tauri";
import type { Comparativa, FuenteNoticias, Noticia, NoticiasData, TipoNoticia } from "../lib/typesNoticias";

// Noticias: todas las fuentes gratis juntas (IBKR vía el motor, Finnhub, Yahoo y SEC), sin duplicados, con tipo,
// tono y una explicación sencilla. Solo informa: el bot no opera con esto.

const TIPOS: { id: TipoNoticia; label: string }[] = [
  { id: "analistas", label: "Analistas" },
  { id: "resultados", label: "Resultados" },
  { id: "oficial", label: "Avisos oficiales" },
  { id: "fusiones", label: "Fusiones" },
  { id: "legal", label: "Legal y reguladores" },
  { id: "macro", label: "Macro" },
  { id: "movimiento", label: "Movimientos" },
  { id: "otras", label: "Otras" },
];
const TIPO_LABEL = Object.fromEntries(TIPOS.map((t) => [t.id, t.label])) as Record<TipoNoticia, string>;

type Vista = "todas" | "cartera" | "importantes";

export function Noticias() {
  const [vista, setVista] = useState<Vista>("todas");
  const [tipo, setTipo] = useState<TipoNoticia | null>(null);
  const [buscar, setBuscar] = useState("");
  const [simbolo, setSimbolo] = useState("");
  const [abierta, setAbierta] = useState<string | null>(null);

  const path = useMemo(() => {
    const q = new URLSearchParams();
    if (tipo) q.set("tipo", tipo);
    if (simbolo) q.set("simbolo", simbolo);
    if (vista === "cartera") q.set("cartera", "true");
    if (vista === "importantes") q.set("importantes", "true");
    const s = q.toString();
    return s ? `/noticias?${s}` : "/noticias";
  }, [tipo, simbolo, vista]);

  const res = useResource<NoticiasData>(path, 60_000);
  const d = res.data;
  // Mientras llega lo de la red, se vuelve a mirar cada pocos segundos.
  useEffect(() => {
    if (!d?.actualizando) return;
    const t = window.setTimeout(res.refresh, 4000);
    return () => window.clearTimeout(t);
  }, [d, res.refresh]);

  if (res.error && !d) return <Card><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!d) return <Card><Empty icon="noticias" title="Cargando noticias…" /></Card>;

  const buscarValor = (e: FormEvent) => {
    e.preventDefault();
    setSimbolo(buscar.trim().toUpperCase());
  };

  return (
    <div className="news-page">
      <Card
        className="news-head"
        title={
          <span className="news-title">
            <Icon name="noticias" size={18} /> Lo último
            {d.actualizando ? <span className="news-live" aria-label="actualizando" /> : null}
          </span>
        }
        subtitle={`${count(d.total, "noticia", "noticias")} · ${d.actualizado ? `red mirada ${ago(d.actualizado)}` : "mirando la red…"} · se actualiza solo`}
        actions={
          <button className="btn small" onClick={res.refresh} disabled={res.loading}>
            <Icon name="refresh" size={13} /> Actualizar
          </button>
        }
      >
        <div className="news-controls">
          <Segmented
            label="Qué noticias"
            value={vista}
            onChange={setVista}
            options={[
              { value: "todas", label: "Todas" },
              { value: "cartera", label: `Mis posiciones${d.cartera.length ? ` (${d.cartera.length})` : ""}` },
              { value: "importantes", label: "Solo importantes" },
            ]}
          />
          <form className="news-search" onSubmit={buscarValor}>
            <input
              className="input"
              value={buscar}
              onChange={(e) => setBuscar(e.target.value)}
              placeholder="Buscar un valor (p. ej. AAPL)"
              aria-label="Buscar un valor"
              maxLength={10}
            />
            {simbolo ? (
              <button type="button" className="btn small" onClick={() => { setSimbolo(""); setBuscar(""); }}>
                <Icon name="x" size={12} /> {simbolo}
              </button>
            ) : (
              <button type="submit" className="btn small">Buscar</button>
            )}
          </form>
        </div>
        <div className="news-chips" role="group" aria-label="Tipo de noticia">
          <button className="chip" aria-pressed={tipo === null} onClick={() => setTipo(null)}>Todas</button>
          {TIPOS.map((t) => (
            <button key={t.id} className="chip" aria-pressed={tipo === t.id} onClick={() => setTipo(tipo === t.id ? null : t.id)}>
              {t.label} <span className="chip-count">{d.tipos[t.id] ?? 0}</span>
            </button>
          ))}
        </div>
      </Card>

      <div className="grid-main-side">
        <div className="news-feed">
          {d.noticias.length === 0 ? (
            <Card>
              <Empty icon="noticias" title={d.actualizando ? "Buscando noticias…" : "No hay noticias con este filtro"}>
                {simbolo
                  ? `Si ${simbolo} es un valor de EE. UU., sus noticias aparecerán en unos segundos.`
                  : "Prueba con «Todas» o mira en «Fuentes» si falta alguna clave."}
              </Empty>
            </Card>
          ) : (
            d.noticias.map((n) => (
              <NewsItem key={n.id} n={n} open={abierta === n.id} onToggle={() => setAbierta(abierta === n.id ? null : n.id)}
                onSymbol={(s) => { setSimbolo(s); setBuscar(s); }} />
            ))
          )}
        </div>
        <aside className="news-side">
          <Resultados d={d} />
          <ConsensoCard d={d} />
          <Fuentes fuentes={d.fuentes} />
          <Comparar filas={d.comparativa} />
        </aside>
      </div>
    </div>
  );
}

function Tono({ n }: { n: Noticia }) {
  if (n.tono === "positiva") return <span className="pill good"><Icon name="up" size={11} /> Buena</span>;
  if (n.tono === "negativa") return <span className="pill bad"><Icon name="down" size={11} /> Mala</span>;
  return <span className="pill">= Neutra</span>;
}

function NewsItem({ n, open, onToggle, onSymbol }: { n: Noticia; open: boolean; onToggle: () => void; onSymbol: (s: string) => void }) {
  const api = useApiClient();
  const [texto, setTexto] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cargando, setCargando] = useState(false);

  const explicar = () => {
    setCargando(true);
    setError(null);
    api<{ explicacion: string }>("/noticias/explicar", { method: "POST", body: { id: n.id }, timeoutMs: CLAUDE_TIMEOUT_MS })
      .then((r) => setTexto(r.explicacion))
      .catch((e: unknown) => setError(e instanceof ApiError ? e.message : String(e)))
      .finally(() => setCargando(false));
  };

  const fuerte = n.importancia >= 0.6;
  return (
    <article className={`news-card${fuerte ? " strong" : ""}${n.en_cartera ? " held" : ""} tone-${n.tono}`}>
      <button className="news-main" onClick={onToggle} aria-expanded={open}>
        <div className="news-meta">
          <span className="news-time" title={new Date(n.hora).toLocaleString()}>{ago(n.hora)}</span>
          <span className="pill accent">{TIPO_LABEL[n.tipo]}</span>
          <Tono n={n} />
          {fuerte ? <span className="pill warn">Importante</span> : null}
          {n.en_cartera ? <span className="pill good"><Icon name="posiciones" size={11} /> En cartera</span> : null}
        </div>
        <h3>{n.titular}</h3>
        <div className="news-sources">{n.fuentes.join(" · ")}</div>
      </button>
      {n.simbolos.length ? (
        <div className="news-symbols">
          {n.simbolos.map((s) => (
            <button key={s} className="chip" onClick={() => onSymbol(s)} title={`Ver solo ${s}`}>{s}</button>
          ))}
        </div>
      ) : null}
      {open ? (
        <div className="news-detail">
          {n.resumen ? <p>{n.resumen}</p> : null}
          <div className="news-explain">
            <strong><Icon name="info" size={13} /> Qué significa</strong>
            <p>{n.explicacion}</p>
            {n.sentimiento_ibkr !== null ? (
              <p className="hint">Puntuación de tono de IBKR: {n.sentimiento_ibkr > 0 ? "+" : ""}{n.sentimiento_ibkr.toFixed(2)} (de −1 a +1).</p>
            ) : null}
          </div>
          {texto ? (
            <div className="news-explain claude">
              <strong><Icon name="chat" size={13} /> Explicado por Claude</strong>
              <p>{texto}</p>
            </div>
          ) : null}
          {error ? <p className="hint">No se ha podido explicar: {error}</p> : null}
          <div className="news-actions">
            {!texto ? (
              <button className="btn small primary" onClick={explicar} disabled={cargando}>
                <Icon name="chat" size={13} /> {cargando ? "Pensando…" : "Explícamelo"}
              </button>
            ) : null}
            {n.url ? (
              <button className="btn small" onClick={() => abrirEnlace(n.url)}>
                Leer la noticia entera
              </button>
            ) : null}
          </div>
          <p className="hint">Solo informa: el bot no compra ni vende por una noticia.</p>
        </div>
      ) : null}
    </article>
  );
}

function Resultados({ d }: { d: NoticiasData }) {
  return (
    <Card title="Próximos resultados" subtitle="De tus posiciones, en las próximas 2 semanas">
      {d.proximos_resultados.length === 0 ? (
        <p className="hint">{d.cartera.length ? "Ninguna de tus posiciones presenta resultados pronto." : "Sin posiciones abiertas."}</p>
      ) : (
        <ul className="news-list">
          {d.proximos_resultados.map((r) => (
            <li key={`${r.simbolo}${r.fecha}`}>
              <strong>{r.simbolo}</strong> · {dateShort(r.fecha)} · {r.hora}
              {r.eps_estimado !== null ? <span className="hint"> · BPA esperado {r.eps_estimado}</span> : null}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function ConsensoCard({ d }: { d: NoticiasData }) {
  if (d.consenso.length === 0) return null;
  return (
    <Card title="Qué dicen los analistas" subtitle="Consenso del último mes (Finnhub)">
      <div className="news-consensus">
        {d.consenso.map((c) => {
          const buy = c.compra_fuerte + c.compra;
          const sell = c.venta + c.venta_fuerte;
          const total = Math.max(1, buy + c.mantener + sell);
          return (
            <div key={c.simbolo}>
              <div className="news-consensus-head"><strong>{c.simbolo}</strong><span className="hint">{c.resumen}</span></div>
              <div className="news-bar" role="img" aria-label={`${buy} comprar, ${c.mantener} mantener, ${sell} vender`}>
                <span className="buy" style={{ width: `${(buy / total) * 100}%` }} />
                <span className="hold" style={{ width: `${(c.mantener / total) * 100}%` }} />
                <span className="sell" style={{ width: `${(sell / total) * 100}%` }} />
              </div>
            </div>
          );
        })}
      </div>
    </Card>
  );
}

const ESTADO: Record<FuenteNoticias["estado"], { label: string; cls: string }> = {
  activa: { label: "Activa", cls: "good" },
  sin_clave: { label: "Falta clave", cls: "warn" },
  sin_datos: { label: "Sin datos", cls: "" },
  error: { label: "No responde", cls: "bad" },
  pendiente: { label: "Mirando…", cls: "" },
};

function Fuentes({ fuentes }: { fuentes: FuenteNoticias[] }) {
  return (
    <Card title="Fuentes" subtitle="Todas gratis">
      <ul className="news-list">
        {fuentes.map((f) => (
          <li key={f.id}>
            <span className={`pill ${ESTADO[f.estado].cls}`}>{ESTADO[f.estado].label}</span> {f.nombre}
            {f.noticias ? <span className="hint"> · {f.noticias}</span> : null}
            {f.detalle ? <div className="hint">{f.detalle}</div> : null}
          </li>
        ))}
      </ul>
    </Card>
  );
}

const CMP: Record<Comparativa["estado"], { label: string; cls: string }> = {
  igual: { label: "Igual", cls: "good" },
  casi: { label: "Casi", cls: "accent" },
  parcial: { label: "A medias", cls: "warn" },
  no: { label: "No", cls: "bad" },
};

function Comparar({ filas }: { filas: Comparativa[] }) {
  const [open, setOpen] = useState(false);
  return (
    <Card
      title="¿Igual que las de pago?"
      subtitle="Frente a Benzinga y Fly on the Wall de IBKR"
      actions={<button className="btn small" onClick={() => setOpen(!open)}>{open ? "Ocultar" : "Ver"}</button>}
    >
      {open ? (
        <ul className="news-list">
          {filas.map((f) => (
            <li key={f.que}>
              <span className={`pill ${CMP[f.estado].cls}`}>{CMP[f.estado].label}</span> <strong>{f.que}</strong>
              <div className="hint">{f.detalle}</div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="hint">
          Lo importante sí: analistas, resultados, avisos oficiales y consenso. Lo que no: el «por qué se mueve» escrito al
          momento, rumores y opciones inusuales.
        </p>
      )}
    </Card>
  );
}
