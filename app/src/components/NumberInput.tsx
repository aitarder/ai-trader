import { useState, type InputHTMLAttributes, type KeyboardEvent } from "react";
import { parseNumber, showNumber } from "../lib/numbers";

type Plain = Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "onBlur" | "onKeyDown" | "min" | "max" | "step" | "type">;

/**
 * Casilla para un número. Se escribe con libertad (coma o punto, borrarla entera): ``onChange`` recibe el número en
 * cuanto lo escrito vale y ``null`` mientras no (en un formulario, el navegador dice qué pasa y no lo manda). Al salir,
 * un número fuera de los límites se lleva al más cercano y lo que no es un número se cambia por ``value``. Con
 * ``step``, las flechas arriba y abajo suben y bajan.
 */
export function NumberInput({
  value,
  onChange,
  min = -Infinity,
  max = Infinity,
  step,
  thousands = false,
  ...rest
}: Plain & {
  value: number | null;
  onChange: (value: number | null) => void;
  min?: number;
  max?: number;
  step?: number;
  /** Dinero: «10.000» son diez mil. */
  thousands?: boolean;
}) {
  const [text, setText] = useState<string | null>(null); // lo que se está escribiendo; si no, se enseña ``value``
  const clamp = (n: number) => Math.min(max, Math.max(min, n));

  const write = (box: HTMLInputElement) => {
    setText(box.value);
    const n = parseNumber(box.value, thousands);
    const problem =
      n === null ? "Escribe un número."
      : n < min ? `Tiene que ser ${showNumber(min, thousands)} o más.`
      : n > max ? `Tiene que ser ${showNumber(max, thousands)} o menos.`
      : "";
    box.setCustomValidity(box.value.trim() ? problem : "");
    onChange(problem ? null : n);
  };
  const leave = (box: HTMLInputElement) => {
    const n = text === null ? null : parseNumber(text, thousands);
    if (n !== null && n !== clamp(n)) onChange(clamp(n));
    box.setCustomValidity("");
    setText(null);
  };
  const arrow = (e: KeyboardEvent) => {
    if (!step || value === null || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    e.preventDefault();
    setText(null);
    onChange(clamp(Number((value + (e.key === "ArrowUp" ? step : -step)).toFixed(6))));
  };

  return (
    <input
      inputMode="decimal"
      autoComplete="off"
      {...rest}
      value={text ?? (value === null ? "" : showNumber(value, thousands))}
      onChange={(e) => write(e.target)}
      onBlur={(e) => leave(e.target)}
      onKeyDown={arrow}
    />
  );
}
