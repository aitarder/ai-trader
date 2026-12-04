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
- `kill_switch.py`: `KillSwitch` con `to_dict`/`from_dict` para guardarlo entre reinicios.
- `risk_engine.py`: `RiskEngine` (cumple `RiskGate`), reglas del docstring de `RiskVerdict`.
