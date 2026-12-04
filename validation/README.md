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

## Validación avanzada (bloque C6)

- `cpcv.py`: CPCV de López de Prado (N grupos contiguos, k de prueba → C(N, k) particiones y C(N−1, k−1) caminos),
  con purga por solape de etiquetas y embargo tras cada bloque de prueba; `run_cpcv` monta los caminos fuera de
  muestra. `probability_of_backtest_overfitting`: PBO por CSCV (Bailey et al. 2017), con purga y embargo opcionales.
- `trial_registry.py`: `TrialRegistry`, registro JSON Lines (solo crece) de TODAS las pruebas. Da el nº de pruebas
  (únicas por huella) y la varianza de sus Sharpe por periodo al Sharpe deflactado, y los retornos para la PBO.
- `robustness.py`: meseta de parámetros (uno a uno y conjunta, ±20 %) y Monte Carlo de drawdowns remezclando las
  operaciones (permutación o bootstrap).
- `advanced.py`: lee la sección `advanced` de la config y `build_advanced_report` añade al informe de C4 los checks
  `cpcv_paths`, `pbo`, `robustness_plateau` y `mc_drawdown` (lo obligatorio que no se haya hecho, suspende).

Probar: `python -m pytest tests/test_validation_cpcv.py tests/test_validation_trial_registry.py
tests/test_validation_robustness.py tests/test_validation_advanced.py`.
