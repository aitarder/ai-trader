import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Puerto fijo 1420: es el que la API local (product_api) admite en CORS y el que espera Tauri en desarrollo.
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: { port: 1420, strictPort: true },
  build: { target: "es2022", outDir: "dist" },
});
