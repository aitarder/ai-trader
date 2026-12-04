# TAREAS — qué construye cada uno, en orden

> **Este es el único plan.** Cada Claude hace los bloques de su humano **en orden**, uno a la vez.
> Cada bloque tiene **una rama fija**: si esa rama ya existe en GitHub (`git branch -r`), el bloque ya está
> empezado → no lo repitas, sigue con él o pasa al siguiente.
> Todos los bloques se conectan por las interfaces de `core/interfaces.py` y los tipos de `core/contracts.py`,
> así que cada uno se puede construir y probar **sin esperar al otro** (usa objetos falsos en los tests).
>
> **Hecho** = código + tests, `pytest` + `ruff` + `mypy` en verde, PR abierto y la casilla marcada aquí (✅).

## Etapa 1 · El motor (lo construimos entre los dos, a la vez)

### Carlos — datos, estrategias, validación y eventos

| # | Bloque | Rama | Estado | Qué entregar |
| --- | --- | --- | --- | --- |
| C1 | `data/` datos point-in-time | `feat/data-ingesta` | ✅ | Fuentes CSV/Yahoo/CCXT, limpieza, almacén Parquet, `PointInTimeReader` (cumple `BarReader`), splits con embargo |
| C2 | `strategies/` las 3 ★ | `feat/estrategias` | ⬜ | `strategies/trend.py` (cruce de medias / canal Donchian), `strategies/mean_reversion.py` (RSI + bandas de Bollinger), `strategies/momentum.py` (momentum relativo entre activos). Cada una hereda de `BaseStrategy`, parámetros en `config/strategies.example.yaml`, devuelve `Signal` con motivo. Tests con velas sintéticas: tendencia clara → LONG, lateral → reversión, sin historia → FLAT |
| C3 | `validation/` walk-forward y métricas | `feat/validation` | ⬜ | `validation/metrics.py`: Sharpe, Sortino, drawdown máximo, Profit Factor, expectancy, nº operaciones (todo neto de costes, a partir de una lista de `Fill` y una curva de equity). `validation/walk_forward.py`: ventanas que avanzan con purga y embargo (reutiliza `data/splits.py`). `validation/deflated_sharpe.py`: Sharpe deflactado según nº de pruebas. `validation/report.py`: `ValidationReport` con `passed: bool` y motivos. Tests con series conocidas |
| C4 | `events/` miedo del mercado | `feat/events` | ⬜ | `events/fear.py`: indicador de miedo a partir del VIX (descargado con `data/`, point-in-time) → `MarketEvent` categoría `miedo` con impacto y urgencia. Implementa `EventSource`. Tests: VIX alto → evento de miedo, VIX normal → nada |

### Sebastián — riesgo, director, simulador y broker

| # | Bloque | Rama | Estado | Qué entregar |
| --- | --- | --- | --- | --- |
| S1 | `risk/` motor de riesgo | `feat/risk` | ⬜ | `risk/costs.py`: comisión IBKR + spread + slippage por clase de activo, pesimista, desde `config/risk_limits.example.yaml`. `risk/risk_engine.py`: `RiskEngine` que cumple `RiskGate`: tamaño = riesgo por operación sobre el **capital asignado**, recorta por exposición por activo y total, bloquea si pérdida diaria o drawdown superan el límite o si `kill_switch_active`. Siempre devuelve motivos y coste estimado. `risk/kill_switch.py`. Tests de cada caso: aprobar, reducir y bloquear |
| S2 | `portfolio/` votación + Monte Carlo | `feat/portfolio` | ⬜ | `portfolio/director.py`: `Director` que cumple la interfaz. v1 sin ML: suma ponderada de votos (pesos en config, corrigiendo estrategias correlacionadas) → probabilidad; `portfolio/monte_carlo.py`: remuestrea retornos recientes y estima prob. de beneficio y peor caso para proponer `proposed_fraction`. Semilla fija (reproducible). Si la probabilidad no supera el umbral → `None`. Tests |
| S3 | `backtest_and_sim/` simulador | `feat/simulador` | ⬜ | `backtest_and_sim/sim_broker.py`: `SimBroker` que cumple `Broker`: ejecuta en la **apertura de la vela siguiente** con costes de `risk/costs.py`, lleva cash, posiciones, equity, pico y equity del día. Tests: compra, venta, costes descontados, no ejecuta con datos del futuro |
| S4 | `execution/` IBKR en paper | `feat/ibkr-paper` | ⬜ | `execution/ibkr_broker.py`: `IbkrBroker` que cumple `Broker` contra la cuenta **paper** de IBKR (TWS/Gateway en el puerto 7497, datos en `.env`). Reconciliación de posiciones al arrancar. Tests con un cliente falso (sin conexión real en CI) |

## Etapa 2 · Juntarlo todo y la interfaz (Sebastián) · Investigación (Carlos)

Empieza cuando los bloques de la Etapa 1 estén ✅ (Sebastián puede empezar S5 con los que ya estén).

### Sebastián — integración e interfaz

| # | Bloque | Rama | Estado | Qué entregar |
| --- | --- | --- | --- | --- |
| S5 | `engine/` integración | `feat/integracion` | ⬜ | `engine/runner.py`: el bucle que conecta todo: para cada vela y activo → `BarReader` → estrategias → `Director` → `RiskGate` → `Broker` → `Journal`. Mismo código con `SimBroker` y con `IbkrBroker`. `engine/journal.py`: diario de decisiones en DuckDB/JSON. `python -m engine.backtest --desde 2015-01-01` lanza un backtest completo con costes e imprime el informe de `validation/`. Test de punta a punta con datos sintéticos |
| S6 | `product_api/` API local | `feat/api` | ⬜ | FastAPI: estado de la cuenta, posiciones, diario, estrategias, lanzar backtest, cambiar capital asignado, modo (simulación / semiautomático / automático) y kill-switch. Tests con el cliente de pruebas de FastAPI |
| S7 | `app/` escritorio | `feat/app` | ⬜ | Tauri + React con las pantallas de `docs/ARQUITECTURA.md` (empezar por Panel principal, Diario y Ajustes con kill-switch) y notificaciones nativas, conectada a `product_api/` |

### Carlos — investigación (mientras Sebastián integra)

Cada investigación es un archivo en `docs/investigacion/` que termina con **"Propuesta concreta"**: qué cambiar en
código o en `config/`, con números. Rama `docs/investigacion-<tema>`. Si propone código del motor, lo deja como
tarea nueva en esta tabla para quien sea su dueño.

| # | Tema | Estado | Qué responder |
| --- | --- | --- | --- |
| I1 | Costes reales IBKR | ⬜ | Comisiones, spreads típicos y slippage por mercado (acciones EE. UU., ETF, cripto, futuros de índices) → valores para `config/risk_limits.example.yaml` |
| I2 | Datos sin sesgo de supervivencia | ⬜ | Fuentes (gratis y de pago) con empresas deslistadas y ajustes corporativos point-in-time; recomendación con coste |
| I3 | Parámetros de las 3 ★ | ⬜ | Qué dice la evidencia académica sobre medias, RSI/Bollinger y momentum relativo; rangos razonables (mesetas, no picos) |
| I4 | Fichas de las estrategias 4–12 | ⬜ | Una ficha por estrategia: lógica, datos que necesita, régimen, evidencia, riesgos. Base para la fase 5 |
| I5 | Noticias y sentimiento | ⬜ | Fuentes de noticias/sentimiento/put-call accesibles por API, coste y cómo usarlas solo para ajustar riesgo |

## Decisiones que solo podéis tomar vosotros (bloquean valores, no código)

- **Capital orientativo y pérdida máxima aceptable.** Hasta entonces, `risk/` usa los valores provisionales de `config/risk_limits.example.yaml`.
- ¿Kraken para más cripto? Proveedor de nube para la fase final.

## Notas

- La rama `claude/project-thread-qrjchg` (otra versión de `data/` con pandas) **no se usa**; queda solo como referencia para C1/I2.
- Lo que no está en esta tabla no se hace sin que Carlos o Sebastián lo pidan.
