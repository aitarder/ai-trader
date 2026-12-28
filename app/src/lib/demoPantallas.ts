// Datos ficticios de las pantallas de S30 para el modo demostración.
import type { ColumnaPaperReal, Escaner, Marcador, Mercado, Riesgo } from "./typesPantallas";

const SYMBOLS: [string, number][] = [["SPY", 598.2], ["QQQ", 521.4], ["NVDA", 142.8], ["GLD", 248.1], ["TLT", 88.3], ["BTC/USD", 98_250]];
const STRATS = ["trend_v1", "mean_reversion_v1", "breakout_v1", "momentum_v1"];

export function demoPantallasRequest(path: string, now: number): unknown {
  const iso = (minsAgo: number) => new Date(now - minsAgo * 60_000).toISOString();
  if (path === "/mercado") {
    const data: Mercado = {
      actualizado: iso(0),
      activos: SYMBOLS.map(([s, p], i) => {
        const dir = i % 3 === 0 ? "long" : i % 3 === 1 ? "flat" : "short";
        return {
          simbolo: s,
          precio: p * (1 + Math.sin(now / 60_000 + i) * 0.002),
          posicion: i === 0 ? 8 : 0,
          decidido: iso(5 + i * 7),
          direccion: dir,
          probabilidad: 0.48 + i * 0.03,
          veredicto: i === 2 ? "reduce" : "approve",
          motivo: dir === "flat" ? "los votos no llegan al umbral" : `mayoría ${dir === "long" ? "al alza" : "a la baja"} con Monte Carlo a favor`,
          motivos_riesgo: i === 2 ? ["tamaño recortado por volatilidad objetivo"] : [],
          votos: STRATS.map((e, j) => ({
            estrategia: e,
            direccion: (i + j) % 3 === 0 ? "long" : (i + j) % 3 === 1 ? "flat" : "short",
            fuerza: 0.3 + ((i + j) % 5) * 0.1,
            confianza: 0.5 + ((i * j) % 4) * 0.1,
            motivo: "señal de ejemplo",
          })),
        };
      }),
    };
    return data;
  }
  if (path === "/marcador") {
    const data: Marcador = {
      operaciones: 34,
      objetivo: 60,
      minimo_para_comparar: 20,
      anteriores: 12,
      velas: ["1d"],
      neto: 212.4,
      costes: 61.2,
      medidas: {
        r_medio: { demo: 0.14, esperado: 0.11, resultado: "igual" },
        acierto: { demo: 0.47, esperado: 0.44, resultado: "igual" },
        neto_pct: { demo: 0.0062, esperado: 0.0048, resultado: "igual" },
      },
      resultado: "igual",
      historia_gana: true,
      veredicto: "bien",
      titulo: "De momento va igual que la historia",
      texto: "Faltan 26 operaciones para poder decidir.",
      dias_restantes: 118,
      origen: "datos ficticios de la demostración",
    };
    return data;
  }
  if (path === "/escaner") {
    const data: Escaner = {
      activo: true,
      sesion: new Date(now).toISOString().slice(0, 10),
      actualizado: iso(240),
      lineas_usadas: 6,
      lineas_max: 100,
      activos: [
        { simbolo: "SPY", clase: "etf", motivo: "posición abierta" },
        { simbolo: "QQQ", clase: "etf", motivo: "universo fijo" },
        { simbolo: "NVDA", clase: "stock", motivo: "escáner: volumen 3,1× la media y momentum alto" },
        { simbolo: "AMD", clase: "stock", motivo: "escáner: hueco de apertura +4 % con liquidez" },
      ],
      fuera: ["TSLA (escáner: …): sin líneas libres (100)"],
      avisos: [],
    };
    return data;
  }
  if (path === "/riesgo") {
    const data: Riesgo = {
      capital_asignado: 10_000,
      equity: 10_240,
      mal_dia: {
        si_saltan_todos_los_stops: 186.5,
        peor_dia_historico_5pct: 142.3,
        sin_stop: [],
        explicacion:
          "Si todos los stops saltaran a la vez, la cuenta perdería como mucho la primera cifra (sin contar huecos de apertura). La segunda es la pérdida de un día malo de los que ya han pasado (1 de cada 20).",
      },
      posiciones: [{ simbolo: "SPY", valor: 4785.6, peso: 0.4786, stop: 575.0, perdida_si_salta_el_stop: 185.6 }],
      limites: [
        { nombre: "Pérdida máxima del día", limite: 0.03, usado: 0.004, explicacion: "Si se alcanza, no entra nada nuevo hasta mañana." },
        { nombre: "Caída máxima total", limite: 0.1, usado: 0.021, explicacion: "Si se alcanza, el bot NO se para solo: el kill-switch es manual («Parar todo»)." },
        { nombre: "Exposición total", limite: 1.5, usado: 0.48, explicacion: "Suma de todas las posiciones frente al capital asignado (usa margen de la cuenta)." },
        { nombre: "Mayor posición", limite: 0.6, usado: 0.48, explicacion: "La posición más cerca de su tope. Ninguna entrada nueva puede pesar más que esto." },
        { nombre: "Riesgo por operación", limite: 0.02, usado: null, explicacion: "Lo máximo que se pierde en una operación si salta su stop." },
      ],
      cortos_permitidos: true,
      operaciones_max_dia: 8,
    };
    return data;
  }
  if (path === "/paper-real") {
    const col = (nombre: string, tipo: ColumnaPaperReal["tipo"], neto: number, aciertos: number, n: number): ColumnaPaperReal => ({
      nombre,
      tipo,
      nota: tipo === "paper_interno" ? "Simulador con los mismos precios reales; nunca envía órdenes a IBKR." : null,
      datos: { resumen: { operaciones: n, acierto: aciertos, resultado_neto: neto, costes_totales: n * 1.1 }, cuenta: { max_drawdown: 0.031, rentabilidad: neto / 10_000 }, decisiones: { total: n * 3 } },
    });
    return {
      columnas: [
        col("Paper IBKR", "paper", 240.1, 0.56, 41),
        col("Paper interno · limitadas", "paper_interno", 262.8, 0.57, 41),
        { nombre: "Dinero real", tipo: "real", datos: null, nota: "Apagado: la cuenta real sigue bloqueada hasta que Carlos y Sebastián lo activen." },
      ],
    };
  }
  return undefined;
}
