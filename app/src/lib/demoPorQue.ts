// Datos ficticios de la pantalla «Por qué» (modo demostración). Mismos textos que escribe product_api/justificaciones.py.
import type { Holdeo, Justificacion, Justificaciones, TipoJustificacion } from "./typesPorQue";

const TSMOM = { estrategia: "Tsmom v1", que_mira: "mira si el precio lleva meses subiendo o bajando de forma sostenida", detalle: "tsmom 12m +18,4 %" };
const TREND = { estrategia: "Trend v2", que_mira: "sigue la tendencia: compara el precio con sus medias de los últimos meses", detalle: "media 20 > media 50" };
const MTF = { estrategia: "Multi timeframe v1", que_mira: "comprueba que las velas de varios plazos (15 min, 30 min, 1 h…) apuntan en la misma dirección", detalle: "3 plazos alcistas a la vez" };
const BREAK = { estrategia: "Breakout v1", que_mira: "detecta cuándo el precio rompe su máximo o su mínimo reciente", detalle: "sin ruptura" };

function ago(now: number, hours: number): string {
  return new Date(now - hours * 3_600_000).toISOString();
}

function events(now: number): Justificacion[] {
  return [
    {
      at: ago(now, 3), simbolo: "MSFT", velas: "1h", tipo: "compra", accion: "stop", resultado: null, a_favor: [], en_contra: [], probabilidad: null,
      que: "Recompró 4 acciones de MSFT a 431,29 $.",
      titular: "Saltó el stop en el broker: el precio llegó al límite de protección",
      puntos: [
        "Era una venta en corto: para cerrarla hay que recomprar las acciones.",
        "La orden stop vivía en el broker desde la entrada, así que salta aunque el bot no esté mirando.",
        "El stop es la pérdida máxima que el bot acepta en cada operación: al tocarlo, sale sin dudar.",
      ],
      detalle_tecnico: "stop fixed ejecutado en el broker: +4 a 431.29",
    },
    {
      at: ago(now, 7), simbolo: "AAPL", velas: "1h", tipo: "compra", accion: "abrir largo", probabilidad: 0.62,
      que: "Compró 10 acciones de AAPL a unos 248,10 $ (≈2.481,00 $).",
      titular: "Apuesta a que sube: Tsmom v1, Trend v2, Multi timeframe v1 lo ven al alza",
      puntos: [
        "3 estrategias votaron a que sube y 1 en contra.",
        "Con todo junto, el bot calcula que operaciones así salen bien unas 6 de cada 10 veces (62 %).",
        "Antes de entrar simuló miles de caminos posibles del precio: de media ganaba un 1,40 % y tocaba el stop en 17 % de ellos. Horizonte medio (días o semanas).",
        "Protección: si el precio va en contra un 3,6 % (hasta unos 239,17 $), sale solo con una orden stop para cortar la pérdida.",
        "Si salta el stop, pierde como mucho un 0,50 % del capital asignado.",
      ],
      a_favor: [TSMOM, TREND, MTF], en_contra: [BREAK], resultado: null,
      detalle_tecnico: "long: votación +0.512 → p=0.701 [tsmom_v1+trend_v2=+0.80×0.62, multi_timeframe_v1=+0.70×1.00]; Monte Carlo medium p=0.620 (media +1.40%, stop 17% de caminos); stop 3.60%",
    },
    {
      at: ago(now, 26), simbolo: "XOM", velas: "1h", tipo: "venta", accion: "cambio de opinión", probabilidad: null,
      que: "Vendió 13 acciones de XOM a unos 152,40 $.",
      titular: "Las estrategias cambiaron de opinión: ahora votan en contra",
      puntos: ["Para mantener, el bot necesita que la votación no se gire en contra. Ahora votan en contra 2 y siguen a favor 1, así que cierra."],
      a_favor: [TREND, MTF], en_contra: [TSMOM], resultado: null,
      detalle_tecnico: "cerrar posición larga: la votación se vuelve en contra (puntuación -0.312, umbral de salida -0.25)",
    },
    {
      at: ago(now, 75), simbolo: "XOM", velas: "1h", tipo: "compra", accion: "abrir largo", probabilidad: 0.58,
      que: "Compró 13 acciones de XOM a unos 145,80 $ (≈1.895,40 $).",
      titular: "Apuesta a que sube: Tsmom v1, Trend v2 lo ven al alza",
      puntos: [
        "2 estrategias votaron a que sube y ninguna en contra.",
        "Con todo junto, el bot calcula que operaciones así salen bien unas 6 de cada 10 veces (58 %).",
        "Protección: si el precio va en contra un 2,5 % (hasta unos 142,16 $), sale solo con una orden stop para cortar la pérdida.",
      ],
      a_favor: [TSMOM, TREND], en_contra: [],
      resultado: { neto: 83.6, cerrada: ago(now, 26), texto: "Ganó 83,60 $ después de costes (2 días abierta)." },
      detalle_tecnico: "long: votación +0.420 → p=0.680 [tsmom_v1+trend_v2=+0.80×0.60]; Monte Carlo medium p=0.580",
    },
    {
      at: ago(now, 80), simbolo: "NVDA", velas: "15m", tipo: "no_entra", accion: "bloqueada", probabilidad: 0.57,
      que: "No compró NVDA.",
      titular: "El director quería entrar, pero el control de riesgo lo frenó",
      puntos: [
        "El control de riesgo tiene la última palabra y sigue reglas fijas: si una operación rompe un límite, no se hace.",
        "Motivo: volatilidad de cartera 13,6 % por encima del objetivo del 10 %.",
      ],
      a_favor: [TREND], en_contra: [], resultado: null,
      detalle_tecnico: "long: votación +0.300 → p=0.620; Monte Carlo medium p=0.570",
    },
  ];
}

function holds(now: number): Holdeo[] {
  return [
    {
      simbolo: "AAPL", velas: "1h", lado: "largo", cantidad: 10, precio_medio: 248.1, precio_actual: 251.3, stop: 239.17, cambio: 0.0129,
      titular: "Mantiene AAPL: la apuesta al alza sigue en pie",
      que: "Tiene 10 acciones de AAPL a 248,10 $ de media. Ahora 251,30 $: va +1,29 % (+32,00 $ sin contar costes).",
      puntos: ["Entró el " + new Date(now - 7 * 3_600_000).toLocaleDateString("es-ES", { day: "2-digit", month: "2-digit" }) + " a que sube porque Tsmom v1, Trend v2, Multi timeframe v1 lo veían al alza (probabilidad 62 %)."],
      por_que_sigue: [
        "El precio no ha tocado el stop (239,17 $): aún queda un 4,8 % de margen.",
        "Las estrategias no se han girado en contra con fuerza suficiente para cerrar: el bot no cambia de idea por un movimiento pequeño.",
        "Abierta hace 7 horas; su plazo es medio (días o semanas): aún no se ha cumplido el tiempo máximo.",
      ],
      cuando_sale: [
        "Si el precio toca el stop, sale solo para cortar la pérdida (o asegurar la ganancia si ya subió).",
        "Si las estrategias cambian de opinión y la votación se gira en contra.",
        "Si se cumple el tiempo de su horizonte y ya nadie vota a favor.",
        "Si llega a un objetivo del plan, recoge parte de la ganancia (salida parcial).",
      ],
      a_favor: [TSMOM, TREND, MTF], cambios_recientes: [], desde: ago(now, 7),
    },
  ];
}

export function demoJustificaciones(now: number, tipo: string | null, limite: number): Justificaciones {
  const all = events(now);
  const count = (t: TipoJustificacion) => all.filter((e) => e.tipo === t).length;
  const chosen = tipo ? all.filter((e) => e.tipo === tipo) : all;
  const mantener = holds(now);
  return {
    mantener,
    conteo: { compra: count("compra"), venta: count("venta"), no_entra: count("no_entra"), mantener: mantener.length },
    total: chosen.length,
    eventos: chosen.slice(0, limite),
  };
}
