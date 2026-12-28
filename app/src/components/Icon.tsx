// Iconos de trazo fino dibujados a mano (sin librerías): 16 px, 1,6 de grosor, heredan el color del texto.

const PATHS = {
  panel: "M2.5 13.5h11M4 11V7.5M8 11V4.5M12 11V8.5",
  posiciones: "M2.5 5.5h11v7a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1zM5.5 5.5V4a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v1.5",
  diario: "M4 2.5h8a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4zM4 2.5v11M6.5 5.5h4M6.5 8h4",
  estrategias: "M3 4.5h3M10 4.5h3M3 11.5h6M13 11.5h-1M6 3v3M10 3v3M9 10v3",
  aprendizaje: "M8 2.5a3.5 3.5 0 0 0-3.5 3.5c0 1.2.6 2.2 1.5 2.8V11h4V8.8c.9-.6 1.5-1.6 1.5-2.8A3.5 3.5 0 0 0 8 2.5zM6.5 13.5h3",
  backtests: "M8 2.5a5.5 5.5 0 1 1-5.2 3.7M2.5 2.8v3.6h3.6M8 5.2V8l2 1.5",
  ajustes:
    "M8 10a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM8 1.8v1.6M8 12.6v1.6M3.6 3.6l1.1 1.1M11.3 11.3l1.1 1.1M1.8 8h1.6M12.6 8h1.6M3.6 12.4l1.1-1.1M11.3 4.7l1.1-1.1",
  stop: "M5.6 2h4.8L14 5.6v4.8L10.4 14H5.6L2 10.4V5.6zM6 6l4 4M10 6l-4 4",
  play: "M5 3.5v9l7-4.5z",
  refresh: "M13 8a5 5 0 1 1-1.5-3.5M13 2.5v3h-3",
  chevron: "M6 4l4 4-4 4",
  plug: "M6 2v3M10 2v3M4.5 5h7v2.5a3.5 3.5 0 0 1-7 0zM8 11v3",
  bell: "M4 11V7a4 4 0 0 1 8 0v4l1 1.5H3zM6.5 14h3",
  info: "M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12zM8 7.5V11M8 5h.01",
  check: "M3.5 8.5l3 3 6-7",
  x: "M4.5 4.5l7 7M11.5 4.5l-7 7",
  up: "M8 12.5v-9M4.5 7L8 3.5 11.5 7",
  down: "M8 3.5v9M4.5 9L8 12.5 11.5 9",
  table: "M2.5 3.5h11v9h-11zM2.5 6.5h11M2.5 9.5h11M6.5 3.5v9",
  velas: "M4 2v12M12 2v12M2.5 5h3v6h-3zM10.5 4h3v5h-3z",
  montecarlo: "M2 8c2-3 4-5 12-6M2 8c3 0 6 1 12 0M2 8c2 3 5 5 12 6",
  chart: "M2.5 12.5l3.5-4 3 2.5 4.5-6",
  estadisticas: "M8 2.5a5.5 5.5 0 1 0 5.5 5.5H8zM10 1.8A4.5 4.5 0 0 1 14.2 6H10z",
  chat: "M3 3.5h10a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H7l-3 2.5V11.5H3a1 1 0 0 1-1-1v-6a1 1 0 0 1 1-1zM5.5 7.5h.01M8 7.5h.01M10.5 7.5h.01",
  equipo:
    "M5.5 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM1.5 13c0-2.2 1.8-4 4-4s4 1.8 4 4M11 7a1.7 1.7 0 1 0 0-3.4M11.5 9.2c1.8.3 3 1.8 3 3.8",
  nota: "M3 2.5h10v8l-3 3H3zM10 13.5v-3h3M5.5 6h5M5.5 8.5h3",
  noticias: "M2.5 3.5h9v9a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1zM11.5 6h2v6.5a1 1 0 0 1-2 0M4.5 6h5M4.5 8.5h5M4.5 11h3",
  competicion: "M5 2.5h6v4a3 3 0 0 1-6 0zM5 3.5H2.8c0 2 .8 3.2 2.4 3.4M11 3.5h2.2c0 2-.8 3.2-2.4 3.4M8 9.5v2.5M5.5 13.5h5M6.5 12h3",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 16, title }: { name: IconName; size?: number; title?: string }) {
  const d = PATHS[name];
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      role={title ? "img" : undefined}
      aria-hidden={title ? undefined : true}
    >
      {title ? <title>{title}</title> : null}
      <path d={d} />
    </svg>
  );
}

export function BrandMark() {
  return (
    <svg className="brand-mark" viewBox="0 0 32 32" aria-hidden="true">
      <defs>
        <linearGradient id="brand-grad" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="var(--accent)" />
          <stop offset="1" stopColor="var(--accent-2)" />
        </linearGradient>
      </defs>
      <rect width="32" height="32" rx="9" fill="url(#brand-grad)" />
      <path
        d="M7 21.5l5.5-6 4 3.5L25 10"
        fill="none"
        stroke="#fff"
        strokeWidth="2.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="25" cy="10" r="2.4" fill="#fff" />
    </svg>
  );
}
