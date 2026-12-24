/**
 * Clave de cada elemento por lo que es, no por el sitio que ocupa. En una lista que empieza por lo más nuevo, con el
 * sitio en la clave, cada novedad cerraba lo que se tuviera abierto (o abría otra cosa). Dos iguales no se repiten.
 */
export function uniqueKeys<T>(items: T[], identity: (item: T) => string): string[] {
  const seen = new Map<string, number>();
  return items.map((item) => {
    const id = identity(item);
    const n = seen.get(id) ?? 0;
    seen.set(id, n + 1);
    return n === 0 ? id : `${id}#${n}`;
  });
}
