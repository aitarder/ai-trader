import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Tests de la interfaz (npm test): las pantallas de verdad sobre un navegador simulado (jsdom) y un servidor falso
// (tests/helpers.tsx). Aparte de vite.config.ts para no tocar cómo se construye la app.
export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.{ts,tsx}"],
    setupFiles: ["tests/setup.ts"],
    env: { TZ: "Atlantic/Canary" }, // la hora de quien la usa: que un test no dependa de dónde se ejecute
    restoreMocks: true,
    css: { include: [/\?raw$/] }, // estilos.test.ts lee las hojas de estilo; sin esto llegan vacías
  },
});
