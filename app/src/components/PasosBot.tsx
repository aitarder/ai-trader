import { useEffect, useRef, useState, type ReactElement } from "react";
import { ApiError, SLOW_TIMEOUT_MS, useApiClient, useResource } from "../lib/api";

// S42: instalar IB Gateway y Tailscale desde la app + guía paso a paso de «Este ordenador es el bot».

export interface Instalacion {
  fase: "inactivo" | "descargando" | "instalando" | "listo" | "manual" | "error";
  progreso: number;
  mensaje: string;
  ventana: string;
  error: string | null;
  comando_manual: string | null;
  instalado: boolean;
}

/** Botón «Instalar …» con barra de progreso y mensaje llano. ``onListo`` se llama una vez al acabar bien. */
export function InstalarBoton({
  programa,
  etiqueta,
  onListo,
}: {
  programa: "gateway" | "tailscale";
  etiqueta: string;
  onListo?: () => void;
}) {
  const api = useApiClient();
  const [inst, setInst] = useState<Instalacion | null>(null);
  const [fallo, setFallo] = useState<string | null>(null);
  const avisado = useRef(false);
  const alAcabar = useRef(onListo); // la de ahora: mientras se instala se ha podido guardar el usuario de IBKR
  alAcabar.current = onListo;
  const ocupado = inst?.fase === "descargando" || inst?.fase === "instalando";
  const ruta = `/bot-local/${programa}/instalar`;

  const poner = (d: Instalacion) => {
    setInst(d);
    if (d.fase === "listo" && !avisado.current) {
      avisado.current = true;
      alAcabar.current?.();
    }
  };
  useEffect(() => {
    if (!ocupado) return;
    const t = window.setInterval(() => {
      api<Instalacion>(`${ruta}/estado`).then(poner).catch(() => undefined);
    }, 1500);
    return () => window.clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ocupado]);

  const lanzar = async () => {
    setFallo(null);
    avisado.current = false;
    try {
      poner(await api<Instalacion>(ruta, { method: "POST" }));
    } catch (e) {
      setFallo(e instanceof ApiError ? e.message : String(e));
    }
  };

  return (
    <div>
      <button className="btn primary" disabled={ocupado} onClick={() => void lanzar()}>
        {ocupado ? "Instalando…" : etiqueta}
      </button>
      {inst && inst.fase !== "inactivo" ? (
        <div style={{ marginTop: 8 }}>
          {inst.fase === "descargando" || inst.fase === "instalando" ? (
            <progress max={100} value={inst.progreso} style={{ width: "100%" }} aria-label={`Progreso: ${inst.progreso} %`} />
          ) : null}
          <p role="status">
            {inst.fase === "descargando" ? `Descargando… ${inst.progreso} %` : inst.mensaje}
          </p>
          {inst.fase === "descargando" && inst.ventana ? <p className="muted">Cuando acabe: {inst.ventana}</p> : null}
          {inst.comando_manual ? <code className="mono" style={{ display: "block", userSelect: "all" }}>{inst.comando_manual}</code> : null}
        </div>
      ) : null}
      {fallo ? <p role="alert">{fallo}</p> : null}
    </div>
  );
}

interface Estado {
  motor: { estado: string };
}
interface Gw {
  instalado: boolean;
  puerto_abierto: boolean;
  ibc_listo: boolean;
  configurado: boolean;
  usuario_guardado: boolean;
  password_guardada: boolean;
}
interface Ts {
  instalado: boolean;
  sesion: boolean;
  direccion: string | null;
}

/** Lista numerada con estado (hecho / ahora / pendiente). Detecta lo ya hecho y marca el primer paso pendiente. */
export function PasosBot() {
  const api = useApiClient();
  const est = useResource<Estado>("/bot-local/estado", 5000);
  const gw = useResource<Gw>("/bot-local/gateway", 5000);
  const ts = useResource<Ts>("/bot-local/tailscale", 8000);
  const found = useResource<{ encontrados: { ruta: string }[]; importado?: { origen: string } | null }>("/bot-local/importar");
  const [usuario, setUsuario] = useState("");
  const [password, setPassword] = useState("");
  const [traido, setTraido] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [abierto, setAbierto] = useState<number | null>(null);

  const refrescar = () => {
    est.refresh();
    gw.refresh();
    ts.refresh();
    found.refresh();
  };
  const accion = async (fn: () => Promise<unknown>, ok: string) => {
    setMsg(null);
    try {
      await fn();
      setMsg(ok);
    } catch (e) {
      setMsg(e instanceof ApiError ? e.message : String(e));
    }
    refrescar();
  };
  const g = gw.data;
  const t = ts.data;
  const hallazgo = found.data?.encontrados[0];
  const hecho = [
    !!g && g.usuario_guardado && g.password_guardada,
    !!g?.instalado,
    !!g?.configurado,
    !!t?.instalado && !!t?.sesion,
    traido || !!found.data?.importado || !hallazgo,
    est.data?.motor.estado === "en_marcha",
    false, // invitar: siempre disponible, nunca «obligatorio»
  ];
  const ahora = hecho.findIndex((h, i) => !h && i < 6);
  const actual = abierto ?? (ahora === -1 ? 6 : ahora);

  const preparar = () =>
    accion(
      () =>
        api("/bot-local/gateway/preparar", {
          method: "POST",
          body: { usuario: usuario || null, password: password || null },
          timeoutMs: SLOW_TIMEOUT_MS,
        }),
      "Listo: el inicio de sesión automático está preparado.",
    ).then(() => setPassword(""));

  const textos: { titulo: string; que: string; cuerpo: ReactElement; falla: string }[] = [
    {
      titulo: "Tu cuenta de IBKR de práctica (paper)",
      que: "Es la cuenta con dinero de mentira donde el bot practica. La app guarda el usuario y la contraseña solo en este ordenador.",
      cuerpo: (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "8px 0" }}>
            <input className="input" aria-label="Usuario de IBKR paper" placeholder="Usuario IBKR paper" value={usuario} onChange={(e) => setUsuario(e.target.value)} autoComplete="off" />
            <input className="input" aria-label="Contraseña de IBKR paper" type="password" placeholder="Contraseña" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="off" />
          </div>
          <button
            className="btn primary"
            disabled={!usuario.trim() || !password}
            onClick={() =>
              void accion(async () => {
                await api("/conexiones/secretos", { method: "PUT", body: { nombre: "IBKR_USUARIO", valor: usuario.trim() } });
                await api("/conexiones/secretos", { method: "PUT", body: { nombre: "IBKR_PASSWORD", valor: password } });
              }, "Guardado en este ordenador.")
            }
          >
            Guardar usuario y contraseña
          </button>
        </>
      ),
      falla: "Si no tienes cuenta paper, créala en la web de IBKR (Configuración de la cuenta → Paper Trading). El usuario paper suele ser distinto del real.",
    },
    {
      titulo: "Instalar IB Gateway",
      que: "Es el programa de IBKR por el que el bot manda las órdenes. Se instala una sola vez.",
      cuerpo: <InstalarBoton programa="gateway" etiqueta="Instalar IB Gateway" onListo={refrescar} />,
      falla: "Si Windows pregunta si permites cambios, pulsa «Sí». Si lo cancelaste o falló, vuelve a pulsar el botón.",
    },
    {
      titulo: "Preparar el inicio automático",
      que: "Así el bot abre IB Gateway e inicia sesión solo, sin que tengas que escribir nada cada día.",
      cuerpo: (
        <button className="btn primary" disabled={!g?.instalado || !hecho[0]} onClick={() => void preparar()}>
          Preparar inicio automático
        </button>
      ),
      falla: "Necesitas haber hecho los pasos 1 y 2. Si da error, pulsa «Comprobar otra vez» y repítelo.",
    },
    {
      titulo: "Instalar Tailscale e iniciar sesión",
      que: "Tailscale crea una red privada entre tu ordenador y el de tu compañero, sin abrir nada a internet.",
      cuerpo: (
        <>
          <InstalarBoton programa="tailscale" etiqueta="Instalar Tailscale" onListo={refrescar} />
          <p className="muted">Al acabar, abre Tailscale (icono junto al reloj) e inicia sesión con la cuenta del equipo.</p>
        </>
      ),
      falla: "Si sigue en «sin sesión», abre Tailscale y pulsa «Connect». Los dos tenéis que usar la misma cuenta.",
    },
    {
      titulo: "Traer mi bot de C:\\AITrader",
      que: "Copia tu bot ya montado a la app. El original no se toca. Si no tienes ninguno, este paso se salta solo.",
      cuerpo: hallazgo ? (
        <button
          className="btn primary"
          onClick={() =>
            void accion(async () => {
              await api("/bot-local/importar", { method: "POST", body: { carpeta: hallazgo.ruta }, timeoutMs: SLOW_TIMEOUT_MS });
              setTraido(true);
            }, `Traído desde ${hallazgo.ruta}.`)
          }
        >
          Traer mi bot de {hallazgo.ruta}
        </button>
      ) : (
        <p className="muted">No he encontrado ningún bot anterior: no hace falta nada.</p>
      ),
      falla: "Si dice que ya existe, es que ya está traído. Para sobrescribir, hazlo desde Ajustes.",
    },
    {
      titulo: "Arrancar el bot y comprobar la Salud",
      que: "Pone el bot a trabajar en práctica. La pantalla «Salud» te dice si todo está en verde.",
      cuerpo: (
        <>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button className="btn primary" onClick={() => void accion(async () => {
              await api("/bot-local/config", { method: "PUT", body: { activo: true } });
              // El motor arranca aunque falle el Gateway (espera a IBKR), pero hay que decir por qué no se ha abierto.
              const fallo = await api("/bot-local/gateway/arrancar", { method: "POST", timeoutMs: SLOW_TIMEOUT_MS }).then(
                () => null,
                (e: unknown) => e,
              );
              await api("/bot-local/motor/arrancar", { method: "POST", timeoutMs: SLOW_TIMEOUT_MS });
              if (fallo && !g?.puerto_abierto) throw fallo;
            }, "Arrancando. Si IBKR usa verificación en dos pasos, aprueba el inicio de sesión en tu móvil (IBKR Mobile).")}>
              Arrancar el bot
            </button>
            <button className="btn" onClick={() => window.dispatchEvent(new CustomEvent("ai-trader-ir", { detail: "panel" }))}>Ver la salud en el Panel</button>
          </div>
        </>
      ),
      falla: "Si IBKR pide aprobar en el móvil, hazlo (la primera vez tarda). Si se queda parado, mira el registro en Ajustes → Este ordenador es el bot.",
    },
    {
      titulo: "Invitar a tu compañero",
      que: "Genera una invitación para que tu compañero vea y controle el bot desde su ordenador. Opcional.",
      cuerpo: (
        <button
          className="btn primary"
          onClick={() => {
            sessionStorage.setItem("equipo-tab", "invitar");
            window.dispatchEvent(new CustomEvent("ai-trader-ir", { detail: "equipo" }));
          }}
        >
          Invitar a un compañero
        </button>
      ),
      falla: "Necesitas Tailscale con sesión iniciada (paso 4). Tu compañero también debe tenerlo.",
    },
  ];

  return (
    <div>
      <ol style={{ listStyle: "none", padding: 0, margin: "12px 0" }}>
        {textos.map((p, i) => {
          const marca = hecho[i] ? "✓" : i === ahora ? "●" : "○";
          const estado = hecho[i] ? "hecho" : i === ahora ? "ahora" : "pendiente";
          const abiertoAhora = i === actual;
          return (
            <li key={p.titulo} style={{ marginBottom: 8 }}>
              <button
                className="btn"
                aria-expanded={abiertoAhora}
                onClick={() => setAbierto(abiertoAhora ? -1 : i)}
                style={{ fontWeight: i === ahora ? 700 : 400 }}
              >
                <span aria-hidden="true">{marca}</span> {i + 1}. {p.titulo} <span className="muted">({estado})</span>
              </button>
              {abiertoAhora ? (
                <div style={{ padding: "8px 0 8px 16px" }}>
                  <p>{p.que}</p>
                  {p.cuerpo}
                  <p style={{ marginTop: 8 }}>
                    <button className="btn" onClick={refrescar}>Comprobar otra vez</button>
                  </p>
                  <p className="muted">Si falla: {p.falla}</p>
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
      {msg ? <p role="status">{msg}</p> : null}
    </div>
  );
}
