import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// Lo que jsdom no trae y las pantallas usan. No cambia nada de lo que se prueba.
class NoResize {
  observe() {}
  unobserve() {}
  disconnect() {}
}
vi.stubGlobal("ResizeObserver", NoResize);
Element.prototype.scrollIntoView = () => Promise.resolve(); // como en los navegadores de ahora
window.matchMedia = (media: string) => Object.assign(new EventTarget(), { matches: false, media }) as MediaQueryList;
// El de verdad cuenta con el reloj real: así un plazo también corre con el reloj simulado de los tests.
AbortSignal.timeout = (ms: number): AbortSignal => {
  const control = new AbortController();
  setTimeout(() => control.abort(new DOMException("Timeout", "TimeoutError")), ms);
  return control.signal;
};

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.stubGlobal("ResizeObserver", NoResize);
  localStorage.clear();
  sessionStorage.clear();
});
