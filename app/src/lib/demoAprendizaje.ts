import type {
  LearningSummary,
  ModelVersion,
  ModelsInfo,
  MonthlyAccuracy,
  ProposalsInfo,
  TrialsInfo,
  WeightSeries,
} from "./typesAprendizaje";

// Datos FICTICIOS de la pantalla Aprendizaje (modo demostración). Misma forma que la API.

const DAY = 86_400_000;
const IDS = ["trend_v1", "breakout_v1", "mean_reversion_v1", "momentum_v1"];

const W: Record<number, Record<string, number>> = {
  1: { trend_v1: 1.1, breakout_v1: 0.9, mean_reversion_v1: 0.8, momentum_v1: 1.0 },
  3: { trend_v1: 1.35, breakout_v1: 0.7, mean_reversion_v1: 0.55, momentum_v1: 1.15 },
  4: { trend_v1: 1.6, breakout_v1: 0.62, mean_reversion_v1: 0.4, momentum_v1: 1.2 },
};

function versions(now: number): ModelVersion[] {
  const rows: [number, number, number, boolean, number, number, string][] = [
    [1, 250, 104, true, 0.676, 0.693, "aprobado: mejora fuera de muestra"],
    [2, 187, 131, false, 0.702, 0.694, "rechazado: no mejora a la referencia"],
    [3, 124, 168, true, 0.664, 0.692, "aprobado: mejora fuera de muestra"],
    [4, 61, 205, true, 0.655, 0.691, "aprobado: mejora fuera de muestra"],
  ];
  return rows.map(([version, ago, n, approved, loss, base, nota]) => ({
    version,
    entrenado: new Date(now - ago * DAY).toISOString(),
    fin_datos: new Date(now - (ago + 1) * DAY).toISOString(),
    operaciones: n,
    aprobada: approved,
    en_uso: version === 4,
    perdida_modelo: loss,
    perdida_referencia: base,
    mejora: base - loss,
    nota,
    pesos: approved ? (W[version] ?? {}) : {},
  }));
}

export function demoModels(now: number): ModelsInfo {
  return { activado: true, versiones: versions(now), en_uso: 4, error: null };
}

function months(now: number): string[] {
  const out: string[] = [];
  const d = new Date(now);
  for (let i = 7; i >= 0; i--) {
    const m = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() - i, 1));
    out.push(`${m.getUTCFullYear()}-${String(m.getUTCMonth() + 1).padStart(2, "0")}`);
  }
  return out;
}

function monthly(now: number): MonthlyAccuracy {
  const ms = months(now);
  const shape: Record<string, number[]> = {
    trend_v1: [0.52, 0.55, 0.58, 0.6, 0.63, 0.64, 0.68, 0.7],
    breakout_v1: [0.55, 0.5, 0.52, 0.48, 0.47, 0.45, 0.44, 0.42],
    mean_reversion_v1: [0.5, 0.52, 0.49, 0.51, 0.5, 0.48, 0.5, 0.49],
    momentum_v1: [0.54, 0.56, 0.55, 0.57, 0.56, 0.58, 0.57, 0.59],
  };
  const trend = { trend_v1: "mejora", breakout_v1: "empeora", mean_reversion_v1: "estable", momentum_v1: "estable" } as const;
  return {
    meses: ms,
    estrategias: IDS.map((id) => ({
      id,
      tendencia: trend[id as keyof typeof trend],
      meses: ms.map((mes, i) => ({ mes, acierto: shape[id]![i]!, votos: 9 + ((i * 3 + id.length) % 7) })),
    })),
  };
}

function trials(now: number): TrialsInfo {
  const serie: TrialsInfo["serie"] = [];
  let best = 0.4;
  for (let i = 1; i <= 34; i++) {
    if (i === 3 || i === 9 || i === 14) best += 0.18;
    const dsr = Math.max(0.05, 0.9 - i * 0.022);
    serie.push({
      n_pruebas: i,
      registrada: new Date(now - (60 - i) * DAY).toISOString(),
      mejor_sharpe: Number(best.toFixed(2)),
      sharpe_deflactado: Number(dsr.toFixed(2)),
    });
  }
  return {
    n_pruebas: 34,
    n_lineas: 37,
    mejor: { estrategia: "director_ml", sharpe_anual: 0.94, registrada: serie[13]!.registrada, notas: "S20 v3: aprobado" },
    sharpe_deflactado: serie[33]!.sharpe_deflactado,
    serie,
    por_estrategia: [
      { id: "breakout_v1", n_pruebas: 12, mejor_sharpe: 0.61 },
      { id: "director_ml", n_pruebas: 4, mejor_sharpe: 0.94 },
      { id: "trend_v1", n_pruebas: 18, mejor_sharpe: 0.88 },
    ],
    sobreajuste: true,
    avisos: [
      "Se han hecho 17 pruebas nuevas desde la 17 y el mejor Sharpe no ha mejorado: probar más variantes sin mejorar es señal de que se está buscando ruido.",
      "El Sharpe deflactado del mejor resultado es 15 %, por debajo del 95 % que se pide: con tantas pruebas, ese Sharpe puede ser suerte.",
    ],
    texto: "34 pruebas distintas (37 líneas; las repetidas cuentan una vez). El Sharpe deflactado es la probabilidad de que el mejor Sharpe no sea suerte dadas tantas pruebas.",
    error: null,
  };
}

function proposals(now: number): ProposalsInfo {
  const at = (d: number) => new Date(now - d * DAY).toISOString();
  return {
    total: 3,
    pendiente: 1,
    validada: 1,
    rechazada: 1,
    ilegibles: 0,
    propuestas: [
      {
        creada: at(1), modelo: "demostración", estrategia: "trend_v1",
        parametros: { slow_ma: 55 }, actuales: { slow_ma: 50 },
        motivo: "La media lenta actual reacciona tarde en los giros de las últimas semanas.",
        estado: "pendiente", validacion: null,
      },
      {
        creada: at(9), modelo: "demostración", estrategia: "breakout_v1",
        parametros: { lookback: 30 }, actuales: { lookback: 20 },
        motivo: "Su acierto baja desde hace 4 meses; una ventana mayor filtraría rupturas falsas.",
        estado: "rechazada", validacion: "No supera el walk-forward: el Sharpe fuera de muestra cae de 0,8 a 0,1.",
      },
      {
        creada: at(23), modelo: "demostración", estrategia: "momentum_v1",
        parametros: { window: 90 }, actuales: { window: 120 },
        motivo: "Una ventana algo más corta coincide con una meseta de resultados estables.",
        estado: "validada", validacion: { dsr: 0.97, pbo: 0.18, walk_forward: "pasa" },
      },
    ],
  };
}

export function demoLearning(now: number): LearningSummary {
  const vs = versions(now);
  const approved = vs.filter((v) => v.aprobada);
  const series: WeightSeries[] = IDS.map((id) => ({
    id,
    puntos: approved.map((v) => ({ version: v.version, entrenado: v.entrenado, peso: v.pesos[id] ?? null })),
  }));
  const prev = approved[approved.length - 2]!.pesos;
  const cur = approved[approved.length - 1]!.pesos;
  const due = new Date(now - 61 * DAY + 63 * DAY);
  return {
    ahora: new Date(now).toISOString(),
    ml: { activado: true, min_operaciones: 100, reentreno_cada_dias: 63, error: null },
    modelo_en_uso: vs[3]!,
    aviso_sin_modelo: null,
    versiones: vs.length,
    pesos: {
      series,
      en_uso: IDS.map((id) => ({
        id, peso: cur[id]!, anterior: prev[id] ?? null, cambio: Number((cur[id]! - (prev[id] ?? 0)).toFixed(2)),
      })),
    },
    proximo_reentreno: {
      ultima_version: 4,
      fecha_prevista: due.toISOString(),
      dias_restantes: 2,
      cada_operaciones: 10,
      cada_dias: 63,
      operaciones_cerradas: 118,
      operaciones_minimas: 100,
      faltan_operaciones: 0,
      toca_ya: false,
      texto: `Próximo reentreno el ${due.toISOString().slice(0, 10)} (en 2 días), o antes si se cierran 6 operaciones más.`,
    },
    acierto_mensual: monthly(now),
    pruebas: (({ n_pruebas, sharpe_deflactado, sobreajuste, avisos, texto }) => ({
      n_pruebas, sharpe_deflactado, sobreajuste, avisos, texto,
    }))(trials(now)),
    propuestas: { total: 3, pendiente: 1, validada: 1, rechazada: 1 },
  };
}

export const demoTrials = trials;
export const demoProposals = proposals;
