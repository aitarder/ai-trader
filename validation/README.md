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

## Validar todas las estrategias con datos reales (bloque V1)

Un solo comando que descarga datos gratis (decisión #25) y pasa cada estrategia por `validation/`: walk-forward con
purga, CPCV, PBO, Sharpe deflactado con el registro de pruebas y robustez con la rejilla de I3, con los costes de
`risk/costs.py`. El informe sale en `reports/validacion_<fecha>.md` (una línea por estrategia: PASA / NO PASA, Sharpe
neto, operaciones, drawdown y motivo). El tramo fuera de muestra de `config/data` no se lee nunca.

En PowerShell, dentro de la carpeta del repo (una sola vez):

```powershell
pip install -e ".[dev,data,sources]"
```

Después:

```powershell
python -m tools.validar_todo --estrategias trend_v1 --rapido --descargar   # prueba corta (descarga + 1 estrategia)
python -m tools.validar_todo --descargar                                   # todo (puede tardar HORAS: déjalo de noche)
python -m tools.validar_todo                                               # repetir sin volver a descargar
python -m tools.validar_todo --solo-descargar                              # solo bajar datos
```

- Universo: `config/validation_universe.example.yaml` (ETF grandes, `^GSPC`, BTC y ETH, y el VIX solo como lectura).
  Cópialo a `config/validation_universe.yaml` para cambiarlo. Si una descarga falla, el resto sigue y se avisa.
- `--parametros i3` (por defecto) valida los valores "a validar" de I3; `--parametros actuales` los de `config/strategies`.
  `--meseta-amplia` añade a la rejilla los valores sueltos de I3. `--rapido` usa menos variantes (solo para probar).
- `--stops fijo trailing`: compara los dos tipos de stop. Hoy `EngineConfig` solo tiene stop fijo, así que el informe
  dice "trailing: no disponible"; cuando el motor lo admita (campo `trailing_stop` o `stop_type`) se activará solo.
- `earnings_v1` sale como OMITIDA: necesita el calendario de resultados (Finnhub), que no hay gratis para este universo.
- Cada ejecución añade sus variantes al registro de pruebas (`var/validation/trials.jsonl`): repetir la validación
  endurece el Sharpe deflactado a propósito.
- Probar sin red: `python -m pytest tests/test_tools_validar_todo.py`.
