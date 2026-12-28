import type { Competicion, PerfilCarrera } from "./typesCompeticion";

// Datos de ejemplo de la competición (modo demostración).

const VERSIONES = [
  { id: "actual", nombre: "El bot de hoy", que_cambia: "Las mismas estrategias y velas que la cuenta paper (1 día; decide tras el cierre y entra en la apertura siguiente)" },
  { id: "diario-compras", nombre: "1 día, solo compras", que_cambia: "Las mismas estrategias en velas de 1 día, pero nunca apuesta a la baja" },
  { id: "intradia", nombre: "El bot de antes", que_cambia: "Las mismas estrategias, pero en velas de 15 min, 30 min y 1 h, como hasta el 25 de diciembre" },
  { id: "aspirantes", nombre: "Estrategias nuevas", que_cambia: "Solo las tres que aún no votan, en velas de 1 h" },
];
const PASO = [0.12, 0.08, -0.05, -0.11]; // % medio al día
const DIAS = 12;

export function demoCompeticion(now: number): Competicion {
  const dias: string[] = [];
  for (let t = now - 86_400_000; dias.length < DIAS; t -= 86_400_000) {
    const d = new Date(t);
    if (d.getUTCDay() % 6 !== 0) dias.unshift(d.toISOString().slice(0, 10));
  }
  const curva = (paso: number, fase: number) => dias.map((dia, i) => ({ dia, valor: 100 + paso * (i + 1) + 0.35 * Math.sin(i * 1.7 + fase) }));
  const perfiles = VERSIONES.map((v, i): PerfilCarrera => {
    const c = curva(PASO[i]!, i);
    const [antes, ultimo] = [c.at(-2)!.valor, c.at(-1)!.valor];
    const operaciones = [5, 4, 21, 14][i]!;
    return {
      ...v,
      capital: 10_000,
      equity: ultimo * 100,
      rentabilidad: ultimo / 100 - 1,
      hoy: ultimo / antes - 1,
      caida_maxima: [0.004, 0.005, 0.013, 0.018][i]!,
      operaciones,
      ganadoras: Math.round(operaciones * 0.45),
      costes: operaciones * 2.3,
      abiertas: i < 2 ? [{ simbolo: "NVDA", cantidad: 6, entrada: 180, precio: 184 }] : [{ simbolo: "XOM", cantidad: -9, entrada: 118, precio: 117 }],
      curva: c,
    };
  }).sort((a, b) => b.rentabilidad - a.rentabilidad);
  return {
    encendida: true,
    simulando: false,
    problema: null,
    versiones: VERSIONES,
    clasificacion: {
      actualizado: new Date(now - 3_600_000).toISOString(),
      desde: dias[0]!,
      hasta: dias.at(-1)!,
      sesiones: DIAS,
      veredicto: "pronto",
      texto: `Tras ${DIAS} sesiones va primero «${perfiles[0]!.nombre}» (+${(perfiles[0]!.rentabilidad * 100).toFixed(2).replace(".", ",")} %). Aún es pronto: hacen falta al menos 20 sesiones y 20 operaciones cerradas para empezar a fiarse.`,
      perfiles,
      referencias: [
        { id: "sp500", nombre: "Comprar el S&P 500 y esperar", curva: curva(0.06, 5) },
        { id: "paper", nombre: "Cuenta paper de IBKR", curva: curva(-0.04, 6) },
      ],
    },
  };
}
