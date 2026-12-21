// Noticias ficticias para el modo demostración.
import type { Noticia, NoticiasData, TipoNoticia } from "./typesNoticias";

const EXPL: Record<TipoNoticia, string> = {
  analistas: "Un banco o analista cambia su opinión o su precio objetivo. Suele mover el precio a corto plazo, sobre todo si es un banco grande, pero el efecto se diluye en días.",
  resultados: "La empresa da sus cuentas o su previsión. Es de lo que más mueve una acción: importa más si supera o falla lo esperado que el número en sí.",
  fusiones: "Compra, venta o fusión de empresas. La comprada suele subir hacia el precio ofrecido; la que compra a veces baja porque paga mucho.",
  legal: "Demandas, multas, investigaciones o permisos (p. ej. la FDA). Pueden pesar mucho si amenazan el negocio principal.",
  macro: "Datos o decisiones que afectan a todo el mercado (tipos de interés, inflación, empleo, aranceles). Mueven casi todas las acciones a la vez.",
  oficial: "Aviso oficial que la empresa entrega al regulador de EE. UU. (SEC). Es la fuente original: muchas noticias de pago salen de aquí minutos después.",
  movimiento: "La noticia cuenta que el precio ya se ha movido con fuerza. Llega tarde para entrar: sirve para entender qué ha pasado.",
  otras: "Noticia general de la empresa o del mercado, sin un efecto claro esperado.",
};

const RAW: [number, string, TipoNoticia, Noticia["tono"], string[], string[], number][] = [
  [4, "Morgan Stanley raises Microsoft price target to $600 from $550, keeps Overweight", "analistas", "positiva", ["MSFT"], ["Briefing.com · analistas", "Finnhub · MarketWatch"], 0.7],
  [11, "Fed holds rates steady, signals two cuts in 2027", "macro", "neutra", [], ["Finnhub · Reuters", "Dow Jones"], 0.7],
  [25, "UNH: aviso oficial 8-K - Current report", "oficial", "neutra", ["UNH"], ["SEC (oficial)"], 0.5],
  [38, "Exxon Mobil shares slump as oil falls below $60", "movimiento", "negativa", ["XOM"], ["Yahoo Finanzas"], 0.6],
  [52, "Citi downgrades Tesla to Sell on margin worries", "analistas", "negativa", ["TSLA"], ["Briefing.com · analistas"], 0.6],
  [75, "Nvidia beats estimates, raises full-year guidance", "resultados", "positiva", ["NVDA"], ["Finnhub · CNBC", "Yahoo Finanzas"], 0.8],
  [120, "Apple to acquire AI startup in $2 billion deal", "fusiones", "neutra", ["AAPL"], ["Dow Jones"], 0.8],
  [190, "FDA approves Eli Lilly obesity pill", "legal", "positiva", ["LLY"], ["Finnhub · Benzinga"], 0.7],
  [260, "Amazon expands same-day delivery to 20 new cities", "otras", "neutra", ["AMZN"], ["Yahoo Finanzas"], 0.0],
];

export function demoNoticiasRequest(method: string, url: URL, body: Record<string, unknown>, now: number): unknown {
  if (method === "POST" && url.pathname === "/noticias/explicar") {
    return {
      id: body.id,
      explicacion:
        "Un banco importante cree que la acción vale más de lo que pensaba y lo ha dicho en público. Eso suele animar a otros inversores a comprar unos días. Lo que no sabemos: si otros bancos opinan igual ni si las cuentas de la empresa lo confirmarán.",
    };
  }
  if (method !== "GET" || url.pathname !== "/noticias") return undefined;
  const held = ["MSFT", "XOM", "UNH"];
  const iso = (m: number) => new Date(now - m * 60_000).toISOString();
  const all: Noticia[] = RAW.map(([m, titular, tipo, tono, simbolos, fuentes, imp], i) => ({
    id: `demo:${i}`,
    titular,
    resumen: "",
    hora: iso(m),
    llegada: iso(m - 1),
    fuentes,
    simbolos,
    url: "",
    tipo,
    tono,
    importancia: imp,
    sentimiento_ibkr: fuentes[0]?.startsWith("Briefing") ? (tono === "negativa" ? -0.7 : 0.8) : null,
    en_cartera: simbolos.some((s) => held.includes(s)),
    explicacion: EXPL[tipo] + (tono === "positiva" ? " En general, suele leerse como buena noticia." : tono === "negativa" ? " En general, suele leerse como mala noticia." : ""),
  }));
  const p = url.searchParams;
  const tipos = Object.fromEntries(Object.keys(EXPL).map((t) => [t, all.filter((n) => n.tipo === t).length])) as Record<TipoNoticia, number>;
  const rows = all.filter(
    (n) =>
      (!p.get("tipo") || n.tipo === p.get("tipo")) &&
      (!p.get("simbolo") || n.simbolos.includes(p.get("simbolo")!)) &&
      (p.get("cartera") !== "true" || n.en_cartera) &&
      (p.get("importantes") !== "true" || n.importancia >= 0.6),
  );
  const data: NoticiasData = {
    actualizado: iso(2),
    actualizando: false,
    total: rows.length,
    noticias: rows,
    tipos,
    cartera: held,
    fuentes: [
      { id: "motor", nombre: "IBKR gratis (Briefing.com, Dow Jones) vía el motor", estado: "activa", detalle: "", noticias: 31, hora: iso(1) },
      { id: "finnhub", nombre: "Finnhub (clave gratis)", estado: "activa", detalle: "", noticias: 64, hora: iso(2) },
      { id: "yahoo", nombre: "Yahoo Finanzas", estado: "activa", detalle: "", noticias: 45, hora: iso(2) },
      { id: "sec", nombre: "SEC EDGAR (avisos oficiales 8-K)", estado: "activa", detalle: "", noticias: 6, hora: iso(2) },
    ],
    consenso: [
      { simbolo: "MSFT", periodo: "2026-12-01", compra_fuerte: 14, compra: 38, mantener: 6, venta: 0, venta_fuerte: 0, resumen: "52 de 58 analistas dicen comprar" },
      { simbolo: "XOM", periodo: "2026-12-01", compra_fuerte: 6, compra: 10, mantener: 13, venta: 1, venta_fuerte: 0, resumen: "16 de 30 analistas dicen comprar" },
      { simbolo: "UNH", periodo: "2026-12-01", compra_fuerte: 8, compra: 17, mantener: 6, venta: 1, venta_fuerte: 0, resumen: "25 de 32 analistas dicen comprar" },
    ],
    proximos_resultados: [{ simbolo: "UNH", fecha: new Date(now + 9 * 86_400_000).toISOString().slice(0, 10), hora: "antes de abrir", eps_estimado: 6.72 }],
    comparativa: [
      { que: "Subidas y bajadas de analistas", estado: "igual", detalle: "Briefing.com (BRFUPDN) llega gratis por IBKR con el motor encendido." },
      { que: "Velocidad", estado: "casi", detalle: "Las de pago llegan en segundos; aquí, en 1-5 minutos." },
      { que: "«Por qué se mueve» escrito al momento", estado: "no", detalle: "Es trabajo de sus redactores. Aquí, el botón «Explícamelo»." },
    ],
  };
  return data;
}
