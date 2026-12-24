import type { IChartApi, ISeriesApi, ISeriesPrimitive, Logical, SeriesAttachedParameter, SeriesType, Time } from "lightweight-charts";
import type { AnalisisGrafico } from "./types";
import { barsPerStep } from "./velas";

// Dibujos de «Analizar este gráfico» (S37) como primitiva de lightweight-charts v5: se pintan en el propio lienzo del
// gráfico, así siguen al zoom y al desplazamiento. Todo se coloca por posición de vela (índice lógico), también el
// futuro (cajas y camino esperado, en pasos del análisis), y por precio. Solo lee lo que calculó el motor: no calcula
// ni envía nada.

export type Group = "niveles" | "liquidez" | "idea" | "camino";

export const GROUPS: { id: Group; label: string; hint: string; color: string }[] = [
  { id: "niveles", label: "Niveles clave", hint: "Soportes, resistencias y zonas de volumen", color: "#6a4ce2" },
  { id: "liquidez", label: "Liquidez", hint: "Máximos y mínimos previos sin romper (buyside / sellside)", color: "#f2a600" },
  { id: "idea", label: "Idea del director", hint: "Entrada, objetivo (verde) y stop (rojo)", color: "#089981" },
  { id: "camino", label: "Camino esperado", hint: "Mediana de Monte Carlo (línea punteada)", color: "#2962ff" },
];

interface Scope {
  context: CanvasRenderingContext2D;
  horizontalPixelRatio: number;
  verticalPixelRatio: number;
  mediaSize: { width: number; height: number };
}
interface Target {
  useBitmapCoordinateSpace(cb: (scope: Scope) => void): void;
}

/** Índice lógico (posición de vela) de un instante. */
function logicalOf(times: number[], t: number): number {
  const i = times.findIndex((x) => x >= t);
  return i >= 0 ? i : Math.max(0, times.length - 1);
}

export class AnalisisPrimitive implements ISeriesPrimitive<Time> {
  private chart: IChartApi | null = null;
  private series: ISeriesApi<SeriesType, Time> | null = null;
  private readonly perStep: number; // velas del gráfico que ocupa un paso del análisis

  constructor(
    private data: AnalisisGrafico,
    private times: number[],
    private groups: Set<Group>,
  ) {
    this.perStep = barsPerStep(times, data.paso_segundos);
  }

  attached(p: SeriesAttachedParameter<Time>): void {
    this.chart = p.chart;
    this.series = p.series;
  }
  detached(): void {
    this.chart = null;
    this.series = null;
  }
  updateAllViews(): void {}

  /** Cuántas velas de futuro hace falta dejar a la derecha para ver cajas y camino. */
  futureBars(): number {
    const h = Math.max(this.data.idea.horizonte_velas ?? 0, this.data.camino?.horizonte ?? 0);
    return h * this.perStep + 6;
  }

  paneViews() {
    const self = this;
    return [
      {
        zOrder: () => "top" as const,
        renderer: () => ({
          // método (no propiedad): TypeScript compara su parámetro de forma bivariante con el de la librería
          draw(target: Target): void {
            self.draw(target);
          },
        }),
      },
    ];
  }

  private draw(target: Target): void {
    const chart = this.chart;
    const series = this.series;
    if (!chart || !series) return;
    const d = this.data;
    const lastIdx = this.times.length - 1;
    target.useBitmapCoordinateSpace(({ context: ctx, horizontalPixelRatio: hr, verticalPixelRatio: vr, mediaSize }) => {
      const x = (logical: number) => {
        const c = chart.timeScale().logicalToCoordinate(logical as Logical);
        return c === null ? null : c * hr;
      };
      const y = (price: number) => {
        const c = series.priceToCoordinate(price);
        return c === null ? null : c * vr;
      };
      const right = mediaSize.width * hr;
      const font = Math.round(11 * Math.min(hr, 2));
      ctx.font = `${font}px sans-serif`;
      ctx.textBaseline = "middle";

      const label = (text: string, px: number, py: number, color: string, align: CanvasTextAlign = "left") => {
        // En pantallas estrechas el texto no puede salirse: se recorta contra el borde derecho.
        const w = ctx.measureText(text).width;
        const left = align === "right" ? px - w : px;
        const fx = Math.max(2 * hr, Math.min(left, right - w - 4 * hr));
        ctx.fillStyle = "rgba(255,255,255,0.78)";
        ctx.fillRect(fx - 2 * hr, py - font * 0.7, w + 4 * hr, font * 1.4);
        ctx.fillStyle = color;
        ctx.textAlign = "left";
        ctx.fillText(text, fx, py);
      };

      if (this.groups.has("niveles")) {
        for (const n of d.niveles) {
          const x0 = x(logicalOf(this.times, n.t_desde));
          const x1 = x(lastIdx + this.futureBars());
          const yHi = y(n.alto);
          const yLo = y(n.bajo);
          const yMid = y(n.precio);
          if (x0 === null || x1 === null || yHi === null || yLo === null || yMid === null) continue;
          const color = n.tipo === "soporte" ? "8,153,129" : "242,54,69";
          ctx.fillStyle = `rgba(${color},0.12)`;
          const top = Math.min(yHi, yLo);
          ctx.fillRect(x0, top, x1 - x0, Math.max(2 * vr, Math.abs(yHi - yLo)));
          ctx.strokeStyle = `rgba(${color},0.8)`;
          ctx.lineWidth = Math.max(1, vr);
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.moveTo(x0, yMid);
          ctx.lineTo(x1, yMid);
          ctx.stroke();
          label(n.etiqueta, x0 + 4 * hr, yMid - font, `rgb(${color})`);
        }
      }

      if (this.groups.has("liquidez")) {
        for (const l of d.liquidez) {
          const x0 = x(logicalOf(this.times, l.t));
          const x1 = x(lastIdx + this.futureBars());
          const yy = y(l.precio);
          if (x0 === null || x1 === null || yy === null) continue;
          ctx.strokeStyle = "#f2a600";
          ctx.lineWidth = Math.max(1, vr);
          ctx.setLineDash([6 * hr, 4 * hr]);
          ctx.beginPath();
          ctx.moveTo(x0, yy);
          ctx.lineTo(x1, yy);
          ctx.stroke();
          ctx.setLineDash([]);
          label(l.etiqueta, x1, yy + (l.lado === "buyside" ? -font : font), "#b07800", "right");
        }
      }

      if (this.groups.has("idea")) {
        for (const c of d.cajas) {
          const x0 = x(lastIdx + c.paso_desde * this.perStep);
          const x1 = x(lastIdx + c.paso_hasta * this.perStep);
          const y0 = y(c.precio_desde);
          const y1 = y(c.precio_hasta);
          if (x0 === null || x1 === null || y0 === null || y1 === null) continue;
          if (c.tipo === "entrada") {
            ctx.strokeStyle = "#555";
            ctx.lineWidth = Math.max(1, vr);
            ctx.setLineDash([3 * hr, 3 * hr]);
            ctx.beginPath();
            ctx.moveTo(x0 - 10 * hr, y0);
            ctx.lineTo(x1, y0);
            ctx.stroke();
            ctx.setLineDash([]);
            label(c.etiqueta, x0 - 10 * hr, y0, "#333", "right");
            continue;
          }
          const rgb = c.color === "verde" ? "8,153,129" : "242,54,69";
          ctx.fillStyle = `rgba(${rgb},0.22)`;
          ctx.strokeStyle = `rgba(${rgb},0.9)`;
          ctx.lineWidth = Math.max(1, vr);
          ctx.fillRect(x0, Math.min(y0, y1), x1 - x0, Math.abs(y1 - y0));
          ctx.strokeRect(x0, Math.min(y0, y1), x1 - x0, Math.abs(y1 - y0));
          label(c.etiqueta, x0 + 4 * hr, y1 + (y1 < y0 ? font : -font), `rgb(${rgb})`);
        }
      }

      if (this.groups.has("camino") && d.camino) {
        ctx.strokeStyle = "#2962ff";
        ctx.lineWidth = Math.max(1.5, 1.5 * vr);
        ctx.setLineDash([2 * hr, 5 * hr]);
        ctx.beginPath();
        let started = false;
        let endX = 0;
        let endY = 0;
        for (const p of d.camino.puntos) {
          const px = x(lastIdx + p.paso * this.perStep);
          const py = y(p.precio);
          if (px === null || py === null) continue;
          if (started) ctx.lineTo(px, py);
          else ctx.moveTo(px, py);
          started = true;
          endX = px;
          endY = py;
        }
        ctx.stroke();
        ctx.setLineDash([]);
        if (started) label(`Camino esperado ${d.camino.mediana_final.toFixed(2)}`, endX, endY, "#2962ff", "right");
      }
    });
  }
}
