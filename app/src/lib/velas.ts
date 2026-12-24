// Cómo son las velas de un gráfico (de 15 minutos, de 1 hora, de un día), a partir de sus horas de cierre en segundos.

const DAY = 86_400;

/** ¿Varias velas en un mismo día? Entonces la fecha no basta: hace falta la hora. */
export function isIntraday(times: number[]): boolean {
  const recent = times.slice(-50);
  return recent.some((t, i) => i > 0 && t - recent[i - 1]! < DAY * 0.8);
}

/**
 * Cuántas velas del gráfico ocupa un paso del análisis. En una acción con velas de 1 hora, un paso de un día son 7: con
 * una por paso, el objetivo a diez días salía dibujado a diez horas.
 */
export function barsPerStep(times: number[], stepSeconds: number): number {
  const inStep = new Map<number, number>();
  for (const t of times.slice(-500)) {
    const step = Math.floor((t - 1) / stepSeconds); // una vela que cierra a medianoche es del día que acaba
    inStep.set(step, (inStep.get(step) ?? 0) + 1);
  }
  // La mediana: ni el primer día y el último, a medias, ni una sesión corta cuentan como lo normal.
  const counts = [...inStep.values()].sort((a, b) => a - b);
  return counts[Math.floor(counts.length / 2)] ?? 1;
}
