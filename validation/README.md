# `validation/`

**Dueño:** Carlos · **Revisor:** Sebastián · **Bloque:** C4 (C6 lo amplía; ver `docs/TAREAS.md`)

- `metrics.py`: Sharpe, Sortino, drawdown máximo, CAGR, volatilidad, Profit Factor, expectancy, acierto,
  exposición y nº de operaciones, NETAS de costes, a partir de la curva de equity y de los `Fill`.
- `walk_forward.py`: ventanas entrenamiento/prueba con purga + embargo dentro del tramo de desarrollo de
  `data/splits.py` (el OOS sigue cerrado), misma regla de pertenencia de velas, ejecución y unión fuera de muestra.
- `deflated_sharpe.py`: PSR y DSR de Bailey y López de Prado (todo por periodo, sin anualizar).
- `report.py`: `ValidationReport` (`passed`, `reasons`, `checks`, métricas) con `build_report` y
  `build_walk_forward_report`. C6 añade CPCV/robustez con `extra_checks` y `pbo`.
- `config.py`: lee `config/validation.example.yaml` (umbrales PROVISIONAL).

Probar: `python -m pytest tests/test_validation_*.py`.
