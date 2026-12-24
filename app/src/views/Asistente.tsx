import { BuscarBot } from "../components/BuscarBot";
import { useState } from "react";
import { PasosBot } from "../components/PasosBot";
import { Icon } from "../components/Icon";
import { Card, Segmented } from "../components/ui";
import { ApiError, PING_TIMEOUT_MS, apiRequest, useApiClient } from "../lib/api";
import { useSettings } from "../lib/settings";

// Asistente de conexión (S26): cuenta del equipo, dónde corre el bot, IBKR paper, IA y fuentes de datos.
// Las claves viajan una sola vez al servidor local (que las guarda en el llavero) y no se muestran ni se guardan aquí.

export const ASISTENTE_OMITIDO_KEY = "ai-trader.asistente.omitido";

export interface EstadoConexiones {
  completo: boolean;
  faltan: string[];
  secretos?: Record<string, boolean>;
}

interface Conexiones {
  ibkr_host: string;
  ibkr_puerto: number;
  ibkr_cuenta: string;
  ia: "claude" | "ollama";
  ollama_url: string;
  bot_donde: "" | "local" | "equipo";
}

type Prueba = { ok: boolean; mensaje: string };
type Paso = 0 | 1 | 2 | 3 | 4 | 5;
const TITULOS = ["Bienvenida", "Dónde corre el bot", "IBKR (paper)", "Inteligencia artificial", "Datos", "Listo"];

function errorText(e: unknown): string {
  return e instanceof ApiError ? e.message : String(e);
}

export function Asistente({ onClose }: { onClose: () => void }) {
  const api = useApiClient();
  const { settings, update } = useSettings();
  const [paso, setPaso] = useState<Paso>(0);
  const [con, setCon] = useState<Conexiones>({
    ibkr_host: "127.0.0.1",
    ibkr_puerto: 7497,
    ibkr_cuenta: "",
    ia: "claude",
    ollama_url: "http://localhost:11434",
    bot_donde: "local",
  });
  const [ibkrPass, setIbkrPass] = useState("");
  const [claveIa, setClaveIa] = useState("");
  const [finnhub, setFinnhub] = useState("");
  const [alpha, setAlpha] = useState("");
  const [pruebas, setPruebas] = useState<Record<string, Prueba>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [donde, setDonde] = useState<"local" | "equipo">("local");
  const [url, setUrl] = useState(settings.apiUrl);
  const [token, setToken] = useState(settings.token);
  const [codigo, setCodigo] = useState("");
  const [usuario, setUsuario] = useState(settings.user);
  const [unido, setUnido] = useState<string | null>(null);

  const set = <K extends keyof Conexiones>(k: K, v: Conexiones[K]) => setCon((c) => ({ ...c, [k]: v }));

  const guardarSecreto = async (nombre: string, valor: string) => {
    if (!valor.trim()) return;
    const r = await api<{ guardado: boolean; donde: string; aviso?: string }>("/conexiones/secretos", {
      method: "PUT",
      body: { nombre, valor: valor.trim() },
    });
    if (r.aviso) setError(r.aviso);
  };

  /** Guarda lo escrito en el paso y llama a «probar». El resultado se enseña con tick verde o aviso. */
  const probar = async (que: string, antes: () => Promise<void>) => {
    setBusy(que);
    setError(null);
    try {
      await antes();
      const r = await api<Prueba>(`/conexiones/probar/${que}`, { method: "POST" });
      setPruebas((p) => ({ ...p, [que]: r }));
    } catch (e) {
      setPruebas((p) => ({ ...p, [que]: { ok: false, mensaje: errorText(e) } }));
    } finally {
      setBusy(null);
    }
  };

  const guardarConexiones = async (extra: Partial<Conexiones> = {}) => {
    await api("/conexiones", { method: "PUT", body: { ...con, ...extra } });
  };

  const unirse = async () => {
    setBusy("unirse");
    setError(null);
    try {
      const r = await apiRequest<{ token: string; usuario: string }>(
        { ...settings, apiUrl: url.trim(), token: "", demo: false },
        "/equipo/unirse",
        { method: "POST", body: { codigo: codigo.trim(), usuario: usuario.trim() } },
      );
      update({ apiUrl: url.trim(), token: r.token, user: r.usuario });
      setToken(r.token);
      setUnido(r.usuario);
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 404
          ? "Este servidor aún no admite códigos de invitación. Pide a tu compañero su dirección y su token y pégalos abajo."
          : errorText(e),
      );
    } finally {
      setBusy(null);
    }
  };

  const siguiente = async () => {
    setError(null);
    if (paso === 1) {
      if (donde === "equipo") {
        update({ apiUrl: url.trim() || settings.apiUrl, token: token.trim(), user: usuario.trim() || settings.user });
      }
      try {
        await guardarConexiones({ bot_donde: donde });
      } catch (e) {
        setError(errorText(e));
        return;
      }
      // Si el bot corre en el ordenador del equipo, IBKR y la IA ya están allí configurados.
      setPaso(donde === "equipo" ? 5 : 2);
      return;
    }
    if (paso === 2 || paso === 3) {
      try {
        await guardarConexiones({ bot_donde: donde });
        if (paso === 2) await guardarSecreto("IBKR_PASSWORD", ibkrPass);
        if (paso === 3) await guardarSecreto("ANTHROPIC_API_KEY", claveIa);
      } catch (e) {
        setError(errorText(e));
        return;
      }
    }
    if (paso === 4) {
      try {
        await guardarSecreto("FINNHUB_API_KEY", finnhub);
        await guardarSecreto("ALPHAVANTAGE_API_KEY", alpha);
      } catch (e) {
        setError(errorText(e));
        return;
      }
    }
    setPaso((paso + 1) as Paso);
  };

  const cerrar = (omitir: boolean) => {
    if (omitir) localStorage.setItem(ASISTENTE_OMITIDO_KEY, "1");
    onClose();
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16, maxWidth: 720 }}>
      <ol className="muted" style={{ display: "flex", gap: 8, flexWrap: "wrap", listStyle: "none", padding: 0, margin: 0, fontSize: 12 }}>
        {TITULOS.map((t, i) => (
          <li key={t} style={{ fontWeight: i === paso ? 700 : 400 }} aria-current={i === paso ? "step" : undefined}>
            {i + 1}. {t}
            {i < TITULOS.length - 1 ? " ›" : ""}
          </li>
        ))}
      </ol>

      {paso === 0 && (
        <Card title="Te damos la bienvenida" subtitle="Vamos a conectar todo desde aquí, sin tocar archivos ni comandos">
          <p>
            En unos pasos dejarás configurado dónde corre el bot, tu cuenta paper de IBKR, la IA que explica las
            operaciones y las fuentes de datos gratuitas. Las claves se guardan cifradas en el llavero de tu sistema y
            nunca se muestran de vuelta. Todo se puede cambiar después en Ajustes.
          </p>
          <p className="muted">Solo operamos en paper (dinero ficticio): los puertos de cuenta real se rechazan.</p>
        </Card>
      )}

      {paso === 1 && (
        <Card title="¿Dónde corre el bot?" subtitle="Puedes cambiarlo cuando quieras">
          <Segmented
            label="Dónde corre el bot"
            value={donde}
            onChange={(v) => setDonde(v)}
            options={[
              { value: "local", label: "Este ordenador" },
              { value: "equipo", label: "El del equipo" },
            ]}
          />
          {donde === "local" ? (
            <>
              <p className="muted">El bot y la API correrán aquí. Sigue estos pasos: la app detecta lo que ya tienes hecho.</p>
              <PasosBot />
            </>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12, marginTop: 12 }}>
              <div className="field">
                <label htmlFor="as-url">Dirección del servidor del equipo</label>
                <input id="as-url" className="input mono" value={url} onChange={(e) => setUrl(e.target.value)} spellCheck={false} placeholder="http://100.x.y.z:8765" />
              </div>
              <BuscarBot onPick={setUrl} />
              <div className="form-row">
                <div className="field" style={{ flex: 1 }}>
                  <label htmlFor="as-user">Tu nombre</label>
                  <input id="as-user" className="input" value={usuario} onChange={(e) => setUsuario(e.target.value)} placeholder="carlos" />
                </div>
                <div className="field" style={{ flex: 1 }}>
                  <label htmlFor="as-code">Código de invitación</label>
                  <input id="as-code" className="input mono" value={codigo} onChange={(e) => setCodigo(e.target.value)} autoComplete="off" />
                </div>
              </div>
              <div className="form-row" style={{ alignItems: "center" }}>
                <button className="btn" disabled={busy !== null || !codigo.trim() || !usuario.trim() || !url.trim()} onClick={unirse}>
                  Unirme con el código
                </button>
                {unido ? <Tick prueba={{ ok: true, mensaje: `Unido como ${unido}.` }} /> : null}
              </div>
              <div className="field">
                <label htmlFor="as-token">…o pega tu token</label>
                <input id="as-token" className="input" type="password" value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />
              </div>
              <div className="form-row" style={{ alignItems: "center" }}>
                <button
                  className="btn"
                  disabled={busy !== null}
                  onClick={() => {
                    setBusy("equipo");
                    apiRequest({ ...settings, apiUrl: url.trim(), token: token.trim(), demo: false }, "/estado", { timeoutMs: PING_TIMEOUT_MS })
                      .then(() => setPruebas((p) => ({ ...p, equipo: { ok: true, mensaje: "El servidor del equipo responde." } })))
                      .catch((e) => setPruebas((p) => ({ ...p, equipo: { ok: false, mensaje: errorText(e) } })))
                      .finally(() => setBusy(null));
                  }}
                >
                  Probar conexión
                </button>
                <Tick prueba={pruebas.equipo} />
              </div>
            </div>
          )}
        </Card>
      )}

      {paso === 2 && (
        <Card title="IBKR (cuenta paper)" subtitle="Abre TWS o IB Gateway en modo paper con la API activada">
          <div className="form-row">
            <div className="field" style={{ flex: 2 }}>
              <label htmlFor="as-host">Dirección</label>
              <input id="as-host" className="input mono" value={con.ibkr_host} onChange={(e) => set("ibkr_host", e.target.value)} />
            </div>
            <div className="field" style={{ flex: 1 }}>
              <label htmlFor="as-port">Puerto</label>
              <input id="as-port" className="input mono" inputMode="numeric" value={con.ibkr_puerto} onChange={(e) => set("ibkr_puerto", Number(e.target.value) || 0)} />
              <span className="hint">7497 TWS paper · 4002 Gateway paper</span>
            </div>
            <div className="field" style={{ flex: 1 }}>
              <label htmlFor="as-acc">Cuenta paper</label>
              <input id="as-acc" className="input mono" value={con.ibkr_cuenta} onChange={(e) => set("ibkr_cuenta", e.target.value)} placeholder="DU1234567" />
            </div>
          </div>
          <div className="field" style={{ marginTop: 12 }}>
            <label htmlFor="as-ipass">Contraseña de IBKR (opcional, para el inicio de sesión automático)</label>
            <input id="as-ipass" className="input" type="password" value={ibkrPass} onChange={(e) => setIbkrPass(e.target.value)} autoComplete="off" />
          </div>
          <Probar que="ibkr" busy={busy} prueba={pruebas.ibkr} onClick={() => probar("ibkr", async () => { await guardarConexiones(); await guardarSecreto("IBKR_PASSWORD", ibkrPass); setIbkrPass(""); })} />
        </Card>
      )}

      {paso === 3 && (
        <Card title="Inteligencia artificial" subtitle="Explica y resume; nunca da órdenes de compra o venta">
          <Segmented
            label="Inteligencia artificial"
            value={con.ia}
            onChange={(v) => set("ia", v)}
            options={[
              { value: "claude", label: "Claude (Anthropic)" },
              { value: "ollama", label: "Ollama (en tu ordenador)" },
            ]}
          />
          {con.ia === "claude" ? (
            <>
              <div className="field" style={{ marginTop: 12 }}>
                <label htmlFor="as-claude">Clave de Anthropic</label>
                <input id="as-claude" className="input" type="password" value={claveIa} onChange={(e) => setClaveIa(e.target.value)} autoComplete="off" placeholder="sk-ant-…" />
                <span className="hint">Si ya la guardaste antes, déjalo en blanco.</span>
              </div>
              <Probar que="claude" busy={busy} prueba={pruebas.claude} onClick={() => probar("claude", async () => { await guardarConexiones(); await guardarSecreto("ANTHROPIC_API_KEY", claveIa); setClaveIa(""); })} />
            </>
          ) : (
            <>
              <div className="field" style={{ marginTop: 12 }}>
                <label htmlFor="as-ollama">Dirección de Ollama</label>
                <input id="as-ollama" className="input mono" value={con.ollama_url} onChange={(e) => set("ollama_url", e.target.value)} />
              </div>
              <Probar que="ollama" busy={busy} prueba={pruebas.ollama} onClick={() => probar("ollama", () => guardarConexiones())} />
            </>
          )}
        </Card>
      )}

      {paso === 4 && (
        <Card title="Datos gratuitos (opcionales)" subtitle="Noticias y calendario de resultados; puedes saltarte este paso">
          <div className="field">
            <label htmlFor="as-fin">Clave de Finnhub</label>
            <input id="as-fin" className="input" type="password" value={finnhub} onChange={(e) => setFinnhub(e.target.value)} autoComplete="off" />
          </div>
          <Probar que="finnhub" busy={busy} prueba={pruebas.finnhub} onClick={() => probar("finnhub", () => guardarSecreto("FINNHUB_API_KEY", finnhub))} />
          <div className="field" style={{ marginTop: 16 }}>
            <label htmlFor="as-alpha">Clave de Alpha Vantage</label>
            <input id="as-alpha" className="input" type="password" value={alpha} onChange={(e) => setAlpha(e.target.value)} autoComplete="off" />
          </div>
          <Probar que="alphavantage" busy={busy} prueba={pruebas.alphavantage} onClick={() => probar("alphavantage", () => guardarSecreto("ALPHAVANTAGE_API_KEY", alpha))} />
        </Card>
      )}

      {paso === 5 && (
        <Card title="Listo" subtitle="Todo queda guardado">
          <ul>
            <li>Bot: {donde === "local" ? "en este ordenador" : "en el ordenador del equipo"}</li>
            {donde === "local" ? <li>IBKR paper: {pruebas.ibkr?.ok ? "conectado" : "sin probar o sin respuesta"}</li> : null}
            {donde === "local" ? <li>IA: {con.ia === "claude" ? "Claude" : "Ollama"} {pruebas[con.ia]?.ok ? "(conectada)" : "(sin probar)"}</li> : null}
          </ul>
          <p className="muted">Puedes volver a abrir este asistente desde Ajustes. Reinicia la app para que el motor use los cambios.</p>
        </Card>
      )}

      {error ? <div className="banner offline" role="alert">{error}</div> : null}

      <div className="form-row" style={{ alignItems: "center" }}>
        {paso > 0 && paso < 5 ? (
          <button className="btn ghost" onClick={() => setPaso((paso - 1) as Paso)}>Atrás</button>
        ) : null}
        <span className="spacer" />
        {paso < 5 ? <button className="btn ghost" onClick={() => cerrar(true)}>Omitir por ahora</button> : null}
        {paso < 5 ? (
          <button className="btn primary" disabled={busy !== null} onClick={siguiente}>
            {paso === 0 ? "Empezar" : paso === 4 ? "Terminar" : "Siguiente"}
          </button>
        ) : (
          <button className="btn primary" onClick={() => cerrar(false)}>Empezar a usar la app</button>
        )}
      </div>
    </div>
  );
}

function Probar({ que, busy, prueba, onClick }: { que: string; busy: string | null; prueba?: Prueba; onClick: () => void }) {
  return (
    <div className="form-row" style={{ alignItems: "center", marginTop: 12 }}>
      <button className="btn" disabled={busy !== null} onClick={onClick}>
        {busy === que ? "Probando…" : "Probar conexión"}
      </button>
      <Tick prueba={prueba} />
    </div>
  );
}

function Tick({ prueba }: { prueba?: Prueba }) {
  if (!prueba) return null;
  return (
    <span className={`pill ${prueba.ok ? "good" : "bad"}`} role="status">
      <Icon name={prueba.ok ? "check" : "x"} size={12} /> {prueba.mensaje}
    </span>
  );
}
