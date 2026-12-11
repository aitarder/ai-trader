# `portfolio/`

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S2 (ver `docs/TAREAS.md`)

El director: votación de estrategias + contraste con Monte Carlo. Entrega `TradeProposal` (o nada).

| Archivo | Qué hace |
| --- | --- |
| `director.py` | `VotingDirector(reader, costs, params=None)` cumple `core.interfaces.Director`. Reglas en su docstring |
| `voting.py` | Voto = signo × strength × confidence; grupos correlacionados pesan `n / (1 + (n−1)·ρ)` |
| `monte_carlo.py` | Bootstrap con semilla fija de retornos recientes, con stop (y gaps) y costes → probabilidad de beneficio |
| `stops.py` | Stop = 2 × ATR(14) / precio, entre 0,5 % y 30 % |
| `params.py` | Lee y valida `config/portfolio.example.yaml` |

v1 sin ML (fórmulas fijas). Los eventos se ignoran. Tipos: `core/contracts.py`. Tests: `tests/test_portfolio_director.py`.

## Director con ML (S20)

`ml_weights.py`: pesos por estrategia aprendidos del diario (operaciones cerradas, netas de costes) con una
regresión logística L2 determinista. Solo se reentrena cada `retrain_every_days` y con `min_trades`; cada versión se
valida fuera de muestra (walk-forward con purga) y se registra en `validation.trial_registry`. Solo una versión
aprobada cambia los pesos (multiplican a los de régimen); si no, la votación es la de S2/S9.
Reentreno: `python -m engine.ml_train`. Configuración: `config/ml.example.yaml`.

## Gestión profesional (S35)

`trade_budget.py`: presupuesto diario de entradas que decide y mide el director con la ventaja neta de costes de sus
operaciones cerradas (solo pasado) y registra con su motivo (`budget_log`); `trade_plan.py`: plan por operación
(entrada, stop, objetivo; se rechaza si beneficio esperado < 2 × riesgo), tamaño según volatilidad, salidas parciales
(opcional) y no entrar en la apertura con velas de 1 h. Todo se configura en `config/portfolio.example.yaml` y está
apagado si la config no trae la sección. El director expone `plans`, `budget_log`, `last_skip_reason` y
`update_outcomes(...)`. Tests: `tests/test_portfolio_gestion_pro.py`.
