import { useState } from "react";
import { NumberInput } from "../components/NumberInput";
import { Card, Empty, ErrorState, Switch, useToast, Dialog } from "../components/ui";
import { ApiError, SLOW_TIMEOUT_MS, useApiClient, useResource } from "../lib/api";

// S40 · Configuración del bot: todo lo que antes pedía tocar archivos (.env, config/*.yaml), desde la app.
// Los campos vienen del servidor (lista blanca); las claves van al llavero con /conexiones/secretos (S26).

interface Campo {
  id: string;
  tipo: "bool" | "int" | "float" | "pct";
  etiqueta: string;
  ayuda: string;
  valor: number | boolean | null;
  defecto: number | boolean | null;
  minimo: number | null;
  maximo: number | null;
  riesgo: boolean;
}
interface Seccion { id: string; titulo: string; ayuda: string; campos: Campo[] }
interface Estrategia { id: string; fija: boolean; activa: boolean; estado: string; motivo?: string }
interface Datos {
  secciones: Seccion[];
  estrategias: Estrategia[];
  avisos: { recibir: Record<string, boolean>; categorias: { id: string; texto: string }[]; tema_puesto: boolean };
  claves: Record<string, boolean>;
  dinero_real_configurado: boolean;
  pendiente_reinicio: boolean;
  puede_reiniciar: boolean;
}
interface Guardado { avisos: string[]; mensaje: string; guardados: unknown[] }

const CLAVES: { nombre: string; etiqueta: string; ayuda: string; secreto: boolean }[] = [
  { nombre: "FINNHUB_API_KEY", etiqueta: "Finnhub (velas en directo, noticias y calendario)", ayuda: "Gratis en finnhub.io.", secreto: true },
  { nombre: "ALPHAVANTAGE_API_KEY", etiqueta: "Alpha Vantage (datos)", ayuda: "Gratis en alphavantage.co.", secreto: true },
  { nombre: "ANTHROPIC_API_KEY", etiqueta: "Claude (explicaciones)", ayuda: "Claude explica; nunca da órdenes.", secreto: true },
  { nombre: "IBKR_USUARIO", etiqueta: "Usuario de IBKR paper", ayuda: "Solo cuentas paper (empiezan por DU o DF en IBKR).", secreto: false },
  { nombre: "IBKR_PASSWORD", etiqueta: "Contraseña de IBKR paper", ayuda: "Se guarda en el llavero del sistema.", secreto: true },
  { nombre: "API_TOKEN", etiqueta: "Token de acceso al panel", ayuda: "Mínimo 16 caracteres. Tras reiniciar el servidor, pon el nuevo token en Ajustes → Servidor del equipo.", secreto: true },
];

// En pantalla los porcentajes van en tantos por ciento (0,015 → 1,5 %); el redondeo solo quita el ruido de los decimales.
const aVista = (c: Campo, v: number) => (c.tipo === "pct" ? Number((v * 100).toFixed(6)) : v);
const deVista = (c: Campo, n: number) => (c.tipo === "pct" ? Number((n / 100).toFixed(8)) : n);

/** Valor en palabras: «Activado/Desactivado» para interruptores, números con formato español y «%» si toca. */
function texto(c: Campo, v: unknown): string {
  if (v === null || v === undefined) return "sin valor";
  if (typeof v === "boolean") return v ? "Activado" : "Desactivado";
  if (typeof v !== "number") return String(v);
  return `${aVista(c, v).toLocaleString("es-ES", { maximumFractionDigits: 4 })}${c.tipo === "pct" ? " %" : ""}`;
}

/** Línea bajo cada opción: el valor actual y, si es distinto, el de fábrica. */
function estadoCampo(c: Campo): string {
  if (c.valor === c.defecto) return `Ahora: ${texto(c, c.valor)} (como viene de fábrica).`;
  return `Ahora: ${texto(c, c.valor)} · Valor de fábrica: ${texto(c, c.defecto)}.`;
}

export function ConfigBot() {
  const res = useResource<Datos>("/config-bot");
  const api = useApiClient();
  const toast = useToast();
  const [edit, setEdit] = useState<Record<string, number | boolean>>({});
  const [confirmar, setConfirmar] = useState<{ campo: Campo; despues: number | boolean }[] | null>(null);
  const [avisos, setAvisos] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [valores, setValores] = useState<Record<string, string>>({});

  // Los cambios sin guardar NO se borran al recargar los datos (guardar una clave, una estrategia o un aviso
  // recarga la pantalla): antes eso apagaba solos los interruptores que aún no se habían guardado.
  if (res.error && !res.data) return <Card><ErrorState error={res.error} onRetry={res.refresh} /></Card>;
  if (!res.data) return <Card><Empty title="Cargando…" /></Card>;
  const d = res.data;

  /** Apunta un cambio sin guardar. Volver a lo que había, o dejar la casilla sin un número, lo quita. */
  const cambiar = (c: Campo, v: number | boolean | null) =>
    setEdit(({ [c.id]: _, ...otros }) => (v === null || v === c.valor ? otros : { ...otros, [c.id]: v }));

  /** Manda algo al servidor. Un fallo queda escrito arriba y sale también en un aviso: la pantalla es muy larga. */
  async function enviar(fn: () => Promise<void>) {
    setError(null);
    try {
      await fn();
    } catch (e) {
      const m = e instanceof ApiError ? e.message : String(e);
      setError(m);
      toast(m);
    }
  }
  const guardar = (confirmarRiesgo: boolean) =>
    enviar(async () => {
      try {
        const r = await api<Guardado>("/config-bot", { method: "PUT", body: { cambios: edit, confirmar_riesgo: confirmarRiesgo } });
        setAvisos(r.avisos);
        toast(r.mensaje);
        setConfirmar(null);
        setEdit({});
        res.refresh();
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 409)) {
          setConfirmar(null); // el motivo sale en la pantalla, que el diálogo tapaba
          throw e;
        }
        setConfirmar(d.secciones.flatMap((s) => s.campos).filter((c) => c.riesgo && c.id in edit)
          .map((campo) => ({ campo, despues: edit[campo.id]! })));
      }
    });
  const reiniciar = () =>
    enviar(async () => {
      const r = await api<{ reiniciado: boolean; mensaje: string }>("/config-bot/reiniciar", { method: "POST", timeoutMs: SLOW_TIMEOUT_MS });
      toast(r.mensaje);
      if (r.reiniciado) setAvisos([]);
      res.refresh();
    });
  const estrategia = (id: string, activa: boolean) =>
    enviar(async () => {
      toast((await api<{ mensaje: string }>("/config-bot/estrategias", { method: "PUT", body: { id, activa } })).mensaje);
      res.refresh();
    });
  const aviso = (id: string, v: boolean) =>
    enviar(async () => {
      await api("/config-bot/avisos", { method: "PUT", body: { recibir: { [id]: v } } });
      res.refresh();
    });
  const clave = (nombre: string) =>
    enviar(async () => {
      const valor = (valores[nombre] ?? "").trim();
      if (!valor) return;
      const r = await api<{ donde: string; aviso?: string }>("/conexiones/secretos", { method: "PUT", body: { nombre, valor } });
      setValores((v) => ({ ...v, [nombre]: "" }));
      toast(r.donde === "llavero" ? "Guardada en el llavero." : (r.aviso ?? "Guardada."));
      res.refresh();
    });
  const sucio = Object.keys(edit).length > 0;

  return (
    <>
      {error ? <p className="hint" role="alert">{error}</p> : null}
      {d.pendiente_reinicio || avisos.length ? (
        <Card title="Reinicia el motor para aplicar">
          <p className="hint">Los cambios se guardan al momento, pero el motor los lee al arrancar.
            {d.puede_reiniciar ? <> <button className="btn small" onClick={reiniciar}>Reiniciar ahora</button></> : null}</p>
          {avisos.map((a) => <p key={a} className="hint">⚠ {a}</p>)}
        </Card>
      ) : null}
      {d.secciones.map((s) => (
        <Card key={s.id} title={s.titulo} subtitle={s.ayuda}>
          {s.campos.map((c) => {
            const v = edit[c.id] ?? c.valor;
            return (
              <div className="field" key={c.id} style={{ marginBottom: 12 }}>
                <label htmlFor={c.id}>{c.etiqueta}{c.riesgo ? " ⚠" : ""}</label>
                {c.tipo === "bool" ? (
                  <Switch checked={v === true} label={c.etiqueta} onChange={(x) => cambiar(c, x)} />
                ) : (
                  <NumberInput id={c.id} className="input mono" style={{ maxWidth: 140 }}
                    value={typeof v === "number" ? aVista(c, v) : null}
                    onChange={(n) => cambiar(c, n === null ? null : deVista(c, n))} />
                )}
                <span className="hint">{c.ayuda}</span>
                <span className="hint">{estadoCampo(c)}</span>
              </div>
            );
          })}
        </Card>
      ))}
      <div className="form-row" style={{ alignItems: "center" }}>
        <button className="btn" disabled={!sucio} onClick={() => guardar(false)}>Guardar cambios</button>
        {sucio ? <button className="btn ghost" onClick={() => setEdit({})}>Descartar</button> : null}
      </div>
      {confirmar ? (
        <Dialog title="Confirma los cambios de riesgo" onClose={() => setConfirmar(null)}>
          <p className="hint">Vas a cambiar los límites que protegen la cuenta{d.dinero_real_configurado ? " (también afectan al dinero real)" : ""}:</p>
          <ul>{confirmar.map(({ campo, despues }) => <li key={campo.id}>{campo.etiqueta}: {texto(campo, campo.valor)} → {texto(campo, despues)}</li>)}</ul>
          <div className="form-row">
            <button className="btn" onClick={() => guardar(true)}>Sí, aplicar</button>
            <button className="btn ghost" onClick={() => setConfirmar(null)}>Cancelar</button>
          </div>
        </Dialog>
      ) : null}
      <Card title="Estrategias" subtitle="Las tres base siempre votan. Las demás solo se pueden encender si la validación las ha aprobado.">
        {d.estrategias.map((e) => (
          <div key={e.id} className="form-row" style={{ alignItems: "center", justifyContent: "space-between" }}>
            <span><strong>{e.id}</strong> <span className="hint">{e.estado}</span></span>
            {e.fija ? null : <Switch checked={e.activa} label={e.id} onChange={(x) => estrategia(e.id, x)} />}
          </div>
        ))}
      </Card>
      <Card title="Avisos en el móvil" subtitle="Elige qué te llega por ntfy.">
        {d.avisos.categorias.map((k) => (
          <div key={k.id} className="form-row" style={{ alignItems: "center", justifyContent: "space-between" }}>
            <span>{k.texto}</span>
            <Switch checked={d.avisos.recibir[k.id] !== false} label={k.texto} onChange={(x) => aviso(k.id, x)} />
          </div>
        ))}
        <div className="field" style={{ marginTop: 12 }}>
          <label htmlFor="cb-tema">Tema de ntfy {d.claves.NTFY_TEMA ? "(guardado)" : "(sin poner)"}</label>
          <input id="cb-tema" className="input mono" value={valores.NTFY_TEMA ?? ""} autoComplete="off" placeholder="ai-trader-tunombre-7Hq29xLp"
            onChange={(e) => setValores((v) => ({ ...v, NTFY_TEMA: e.target.value }))} />
          <span className="hint">Largo e inventado (12+ letras o números): quien lo sepa puede leer tus avisos. Reinicia el servidor para aplicarlo.</span>
          <button className="btn small" onClick={() => clave("NTFY_TEMA")}>Guardar tema</button>
        </div>
      </Card>
      <Card title="Datos y claves" subtitle="Se guardan en el llavero del sistema, nunca en archivos de configuración ni en GitHub. Nunca se vuelven a enseñar.">
        {CLAVES.map((k) => (
          <div className="field" key={k.nombre} style={{ marginBottom: 12 }}>
            <label htmlFor={k.nombre}>{k.etiqueta} {d.claves[k.nombre] ? "· guardada" : "· sin poner"}</label>
            <input id={k.nombre} className="input mono" type={k.secreto ? "password" : "text"} autoComplete="off" value={valores[k.nombre] ?? ""}
              onChange={(e) => setValores((v) => ({ ...v, [k.nombre]: e.target.value }))} placeholder={d.claves[k.nombre] ? "déjalo en blanco para no cambiarla" : ""} />
            <span className="hint">{k.ayuda}</span>
            <button className="btn small" disabled={!(valores[k.nombre] ?? "").trim()} onClick={() => clave(k.nombre)}>Guardar</button>
          </div>
        ))}
      </Card>
      <Card title="Equipo" subtitle="Los usuarios y sus tokens se crean desde Equipo → Invitar (no hace falta tocar TEAM_USERS)." >
        <p className="hint">Abre la pantalla Equipo del menú para invitar a alguien.</p>
      </Card>
    </>
  );
}
