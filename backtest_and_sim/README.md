# `backtest_and_sim/`

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S3 (ver `docs/TAREAS.md`)

Backtest vela a vela con NautilusTrader, estrés y paper trading.

Tipos de entrada y salida: `core/contracts.py`. Detalle completo en `docs/ARQUITECTURA.md`.

## Hecho (S3)

- `sim_broker.py` → `SimBroker(reader, costs, *, initial_cash=None, quantity_rules=None, actions=None)` cumple
  `core.interfaces.Broker`.
  `submit` deja la orden pendiente; `fills(now)` la ejecuta en la apertura de la primera vela con
  `timestamp > envío` y `available_at <= now`, con `CostEstimator`; `state(now)` valora al último cierre conocido.
  Extras para el motor: `pending_orders`, `pending_instruments()`, `equity_curve` (formato de `validation/`),
  `fill_history` y `applied_actions`.
- Cantidades: una entrada que no cumple el paso y el mínimo del activo (`risk.quantity`) lanza `ValueError`.
- Acciones corporativas (C3, con `actions`): los splits cambian la posición (la fracción se cobra en efectivo) y
  los dividendos van al cash, en su ex-date, como en un broker real.
- Reglas completas en el docstring del módulo. No simula stops (el motor cierra con FLAT).
- Un FLAT anula las entradas pendientes de su activo; activar el kill-switch con `configure` anula todas las
  entradas pendientes y, mientras siga activo, `submit` ignora las entradas nuevas (los cierres siguen).
