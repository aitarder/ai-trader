// Lo que se guarda en este dispositivo. El navegador puede no dejar (Safari con las cookies bloqueadas, sin sitio): la
// app sigue con sus valores de siempre en vez de quedarse en blanco.

export function readStored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeStored(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // vale mientras la app siga abierta
  }
}
