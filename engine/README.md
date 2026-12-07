# `engine/`

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S5 (ver `docs/TAREAS.md`)

Junta todos los módulos con las interfaces de `core/interfaces.py`: datos → estrategias → director → riesgo →
broker (simulado o IBKR) → diario. El mismo `Engine.step(now)` sirve para backtest, paper y real.

| Archivo | Qué hace |
| --- | --- |
| `runner.py` | `Engine`: orden fijo de cada paso, stops por cierre, órdenes pendientes, estado proyectado, controles (capital asignado, kill-switch) |
| `clock.py` | `GuardedReader`: todos los módulos leen velas a través de él; leer después del "ahora" da `LookAheadError` |
| `journal.py` | Diario JSONL (`decision`, `fill`, `equity`, `note`), consultable con DuckDB (`read_json_auto`) |
| `state.py` | Estado que sobrevive a reinicios: kill-switch, capital, stops, pendientes, entradas soltadas, último lote de ejecuciones, última vela vista |
| `live.py` | `python -m engine.live --bucle`: el mismo motor con `IbkrBroker` en **paper**, un paso cada `interval_minutes` mientras el mercado esté abierto (S19, `config/live.example.yaml`) |
| `backtest.py` | `python -m engine.backtest --desde 2015-01-01` con las piezas reales (S1, S2, S3, C2) |

Acciones corporativas (C3): estrategias y director leen precios ajustados point-in-time (`AdjustedReader` encima
del lector precargado SIN ajustar; precargar uno ajustado daría look-ahead y se rechaza) y el `SimBroker` ejecuta a
precios reales y aplica splits y dividendos a las posiciones. CSV: `--acciones` o `corporate_actions_path` de
`config/data`.

Configuración: `config/engine.example.yaml`. Pruebas: `python -m pytest tests/test_engine_*.py`.
