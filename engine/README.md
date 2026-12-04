# `engine/`

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S5 (ver `docs/TAREAS.md`)

Junta todos los módulos con las interfaces de `core/interfaces.py`: datos → estrategias → director → riesgo →
broker (simulado o IBKR) → diario. El mismo `Engine.step(now)` sirve para backtest, paper y real.

| Archivo | Qué hace |
| --- | --- |
| `runner.py` | `Engine`: orden fijo de cada paso, stops por cierre, órdenes pendientes, estado proyectado, controles (capital asignado, kill-switch) |
| `clock.py` | `GuardedReader`: todos los módulos leen velas a través de él; leer después del "ahora" da `LookAheadError` |
| `journal.py` | Diario JSONL (`decision`, `fill`, `equity`, `note`), consultable con DuckDB (`read_json_auto`) |
| `state.py` | Estado que sobrevive a reinicios: kill-switch, capital, stops, pendientes, última vela vista |
| `backtest.py` | `python -m engine.backtest --desde 2015-01-01` con las piezas reales (S1, S2, S3, C2) |

Configuración: `config/engine.example.yaml`. Pruebas: `python -m pytest tests/test_engine_*.py`.
