import { expect, it } from "vitest";
import { activeAlerts, DEFAULT_ALERTS } from "../src/lib/alerts";
import type { Health } from "../src/lib/typesFuncional";

function health(late: string[], fresh: string[] = []): Health {
  const velas = [...late, ...fresh].map((simbolo) => ({ simbolo, atrasada: late.includes(simbolo), texto: "Última vela hace 3 h" }));
  return { velas, motor: { mercado_abierto: true, minutos_desde_ultimo_paso: 2 } } as unknown as Health;
}

it("si falla la fuente de velas sale una alerta, no una por activo", () => {
  const all = activeAlerts(DEFAULT_ALERTS, null, health(["AAPL", "MSFT", "AMZN", "META", "JPM"], ["XOM"]));
  expect(all).toEqual([
    {
      key: "velas",
      title: "Velas atrasadas: 5 activos",
      body: "AAPL, MSFT, AMZN y 2 más. Sin velas nuevas el bot no decide nada con ellos.",
    },
  ]);
  // Mientras se van recuperando es la misma alerta: no se vuelve a avisar.
  const some = activeAlerts(DEFAULT_ALERTS, null, health(["AAPL"], ["MSFT", "AMZN"]));
  expect(some).toEqual([{ key: "velas", title: "Vela atrasada: AAPL", body: "Última vela hace 3 h" }]);
  expect(activeAlerts(DEFAULT_ALERTS, null, health([], ["AAPL"]))).toEqual([]);
});
