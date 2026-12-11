# `risk/`

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S1 (ver `docs/TAREAS.md`)

Motor de riesgo determinista: tamaño, pérdida diaria/total, drawdown, exposición, kill-switch, costes y slippage.

Tipos de entrada y salida: `core/contracts.py`. Detalle completo en `docs/ARQUITECTURA.md`.

## Uso

```python
from risk import CostModel, KillSwitch, RiskEngine, load_risk_limits

engine = RiskEngine(load_risk_limits(), CostModel.from_config(), KillSwitch())
verdict = engine.evaluate(proposal, state, price, now)  # APPROVE / REDUCE / BLOCK con motivos y checks
```

- `limits.py`: valida `config/risk_limits.example.yaml` (falla al arrancar si un valor está mal).
- `costs.py`: `CostModel` (cumple `CostEstimator`), única fuente de costes para portfolio y simulador.
  Costes por clase de activo y, opcionalmente, por bolsa (`costs.exchanges`, S8): comisión en % con mínimo,
  tope `commission_max_rate` e impuesto `buy_tax_rate` que solo se cobra en compras. **Signo de la cantidad:**
  positiva = compra, negativa = venta; si no se sabe el lado, positiva (se cobra el impuesto, lado prudente).
- `kill_switch.py`: `KillSwitch` con `to_dict`/`from_dict` para guardarlo entre reinicios.
- `risk_engine.py`: `RiskEngine` (cumple `RiskGate`), reglas del docstring de `RiskVerdict`. Si el estado de la
  cuenta trae NaN o infinitos, bloquea las entradas (cerrar sigue permitido).
- `quantity.py`: `QuantityRules`, paso y mínimo de cantidad por activo (sección `quantity` de la config).
  Se redondea siempre hacia abajo, así que nunca se arriesga más que el límite. Acciones y ETF van en unidades
  enteras porque IBKR no acepta fracciones de acción por su API; cripto, con 8 decimales. Lo leen igual
  `RiskEngine`, `VotingDirector`, `SimBroker` e `IbkrBroker` (este último no arranca si acciones o ETF admiten
  fracciones). Con poco capital, una propuesta que no llega a 1 acción entera se bloquea y el motivo dice cuánto
  se arriesgaría con 1 acción frente al riesgo permitido.
- `trade_limit.py` (S35): `DailyEntryLimit`, techo fijo de entradas nuevas por día UTC (`max_trades_per_day` en la
  config). Solo cuentan las entradas aprobadas o reducidas; cierres, stops y bloqueos no cuentan. El director decide
  cuántas hacen falta (presupuesto adaptativo) pero nunca pasa de este techo. `to_dict`/`from_dict` para guardarlo.
