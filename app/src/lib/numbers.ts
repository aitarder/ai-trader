// Números escritos a mano en una casilla, como se escriben aquí: con coma decimal (y también con punto).

/**
 * Lo que dice el texto, o ``null`` si no es un número. «1,5» y «1.5» son uno y medio. Con ``thousands`` (dinero), un
 * separador seguido de tres cifras separa miles: «10.000» de capital son diez mil, no diez.
 */
export function parseNumber(text: string, thousands = false): number | null {
  const clean = text.replace(/[\s$€%]/g, "");
  if (!/^-?[\d.,]*\d[\d.,]*$/.test(clean)) return null;
  const seps = clean.match(/[.,]/g) ?? [];
  // El último separador es el de los decimales, salvo que se repita («1.000.000»).
  const onlyThousands =
    (seps.length > 1 && seps.at(-1) === seps.at(-2)) || (thousands && /^-?[1-9]\d{0,2}[.,]\d{3}$/.test(clean));
  const cut = seps.length === 0 || onlyThousands ? clean.length : Math.max(clean.lastIndexOf("."), clean.lastIndexOf(","));
  const whole = clean.slice(0, cut);
  if (/[.,]/.test(whole) && !/^-?\d{1,3}([.,])\d{3}(\1\d{3})*$/.test(whole)) return null; // «1..5», «1.2.3»
  return Number(`${whole.replace(/[.,]/g, "") || "0"}.${clean.slice(cut + 1) || "0"}`);
}

/** El número tal como se vuelve a escribir: con coma y, si es dinero, con punto de miles. */
export function showNumber(value: number, thousands = false): string {
  return new Intl.NumberFormat("es-ES", { maximumFractionDigits: 6, useGrouping: thousands ? "always" : false }).format(value);
}
