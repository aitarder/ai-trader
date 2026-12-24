import { expect, it } from "vitest";

// Un color que no existe no da error: el navegador usa el de reserva. Así salían blancas, sobre el tema negro, las
// barras de Riesgo (parecían llenas estando a cero) y el fondo de la pantalla del PIN.

const files = import.meta.glob<string>(["../src/**/*.{ts,tsx,css}", "../index.html"], { query: "?raw", import: "default", eager: true });

it("todos los colores y medidas de los estilos (var(--…)) existen", () => {
  const sources = Object.entries(files);
  const defined = new Set(sources.flatMap(([, text]) => [...text.matchAll(/(--[\w-]+)"?\]?\s*:/g)].map((m) => m[1])));
  expect(defined.size, "se leen las hojas de estilo").toBeGreaterThan(30);
  const missing = sources.flatMap(([file, text]) =>
    [...text.matchAll(/var\(\s*(--[\w-]+)/g)].filter((m) => !defined.has(m[1])).map((m) => `${file}: ${m[1]}`),
  );
  expect(missing).toEqual([]);
});
