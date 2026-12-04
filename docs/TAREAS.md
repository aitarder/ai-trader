# TAREAS — qué construye cada uno, en orden

> **Este es el único plan.** Cada Claude hace los bloques de su humano **en orden**, uno a la vez, siguiendo los
> pasos de `CLAUDE.md` (reservar la rama al empezar, continuar si ya existe, nunca empezar de cero ni forzar).
> Los bloques se conectan por `core/interfaces.py` y `core/contracts.py`: cada uno se construye y se prueba **sin
> esperar al otro** (en los tests, objetos falsos para lo que todavía no existe).
>
> Estados: ⬜ pendiente · ✅ hecho (se marca en la rama del bloque, dentro del mismo PR).
> **Hecho** = código + tests, pytest + ruff + mypy en verde, PR abierto con la casilla en ✅.
> Dentro de tu módulo puedes crear los archivos auxiliares que necesites aunque no aparezcan aquí.

## Etapa 1 · El motor (los dos a la vez)

### Carlos — datos, estrategias, validación y eventos

| # | Bloque | Rama | Estado | Qué entregar |
| --- | --- | --- | --- | --- |
| C1 | `data/` datos point-in-time | `feat/data-ingesta` | ✅ | Fuentes CSV/Yahoo/CCXT, limpieza, almacén Parquet, `PointInTimeReader` (cumple `BarReader`), splits con embargo |
| C2 | `strategies/` las 3 ★ | `feat/estrategias` | ⬜ | `trend.py` (cruce de medias + canal Donchian), `mean_reversion.py` (RSI + Bollinger; caída extrema → LONG, subida extrema → SHORT, y FLAT si hay tendencia fuerte), `momentum.py` (momentum relativo entre activos: recibe un `BarReader` y el universo en el constructor, porque `on_bars` solo trae un activo). Todas heredan de `BaseStrategy`, parámetros en `config/strategies.example.yaml`, `Signal` con motivo. Horizonte: el principal de la tabla de ARQUITECTURA. Tests con velas sintéticas |
| C3 | `data/` ajustes corporativos | `feat/data-ajustes` | ⬜ | Splits y dividendos aplicados **point-in-time** al leer (solo con información conocida en `as_of`), opción en `PointInTimeReader`. Sin esto las estrategias ven un split como un desplome. Tests con un split de ejemplo |
| C4 | `validation/` métricas y walk-forward | `feat/validation` | ⬜ | `metrics.py` (Sharpe, Sortino, drawdown máximo, Profit Factor, expectancy, nº operaciones; netas de costes, a partir de `Fill` y curva de equity), `walk_forward.py` (ventanas con purga y embargo, reutiliza `data/splits.py`), `deflated_sharpe.py`, `report.py` (`ValidationReport` con `passed` y motivos). Tests con series conocidas |
| C5 | `events/` miedo del mercado | `feat/events` | ⬜ | `events/fear.py`: VIX (símbolo `^VIX` con la fuente Yahoo de `data/`, guardado como `AssetClass.INDEX`) → `MarketEvent` categoría `miedo` con impacto y urgencia; implementa `EventSource`. Tests: VIX alto → evento, normal → nada |

### Sebastián — riesgo, director, simulador y broker

| # | Bloque | Rama | Estado | Qué entregar |
| --- | --- | --- | --- | --- |
| S1 | `risk/` motor de riesgo | `feat/risk` | ⬜ | `limits.py` (carga y valida `config/risk_limits.example.yaml`), `costs.py` (`CostModel` con la sección `costs` de esa config: comisión + medio spread + slippage; lo reutiliza el simulador), `kill_switch.py` (bloquea entradas nuevas, deja cerrar, solo lo desactiva una persona), `risk_engine.py` (`RiskEngine` cumple `RiskGate`). Las reglas exactas de tamaño, cierre (FLAT), signos y `checks` están en el docstring de `RiskVerdict`. SHORT se bloquea mientras `allow_short: false`. Tests de aprobar, reducir y bloquear para cada límite |
| S2 | `portfolio/` votación + Monte Carlo | `feat/portfolio` | ⬜ | `director.py` cumple `Director`. v1 sin ML: suma ponderada de votos (pesos en config; estrategias correlacionadas cuentan casi como una) → probabilidad. `monte_carlo.py`: remuestrea retornos recientes (semilla fija) para estimar probabilidad de beneficio y peor caso y fijar `proposed_fraction`. `stop_distance` a partir de la volatilidad (p. ej. 2 × ATR / precio). Si la probabilidad no supera el umbral → `None`. Tests |
| S3 | `backtest_and_sim/` simulador | `feat/simulador` | ⬜ | `sim_broker.py`: `SimBroker` cumple `Broker`; ejecuta en la **apertura de la vela siguiente** con `risk/costs.py`; lleva cash, posiciones (`last_price` actualizado), equity, pico y equity de inicio del día. El sentido de la orden sale de `proposal.direction` (`approved_quantity` va sin signo; FLAT cierra todo). Tests: compra, cierre, costes descontados, nunca usa datos del futuro |
| S4 | `execution/` IBKR en paper | `feat/ibkr-paper` | ⬜ | `ibkr_broker.py`: `IbkrBroker` cumple `Broker` contra la cuenta **paper** de IBKR (TWS/Gateway, puerto 7497, datos en `.env`); reconcilia posiciones al arrancar. Tests con un cliente falso (sin conexión real) |

## Etapa 2 · Juntarlo todo y la interfaz (Sebastián) · Investigación (Carlos)

Cada uno empieza su Etapa 2 cuando ha terminado sus bloques de la Etapa 1 (Sebastián puede ir integrando lo que ya esté ✅).

### Sebastián — integración e interfaz

| # | Bloque | Rama | Estado | Qué entregar |
| --- | --- | --- | --- | --- |
| S5 | `engine/` integración | `feat/integracion` | ⬜ | `engine/runner.py`: para cada vela y activo → `BarReader` → estrategias → `Director` → `RiskGate` → `Broker` → `Journal` (mismo código con `SimBroker` e `IbkrBroker`). `engine/journal.py`: diario en DuckDB/JSON. `python -m engine.backtest --desde 2015-01-01` lanza un backtest completo y muestra el informe de `validation/`. Guarda el estado del kill-switch entre reinicios. Test de punta a punta con datos sintéticos |
| S6 | `product_api/` API local | `feat/api` | ⬜ | FastAPI: estado de la cuenta, posiciones, diario, estrategias, lanzar backtest, capital asignado, modo (simulación / semiautomático / automático) y kill-switch. Tests con el cliente de pruebas de FastAPI |
| S7 | `app/` escritorio | `feat/app` | ⬜ | Tauri + React con las pantallas de ARQUITECTURA (primero Panel principal, Diario y Ajustes con kill-switch) y notificaciones nativas, conectada a `product_api/` |

### Carlos — investigación

Un archivo por tema en `docs/investigacion/` que termina con **"Propuesta concreta"** (qué cambiar en código o en
`config/`, con números y fuentes). Rama `docs/investigacion-<tema>`. Si propone código del motor, lo añade como
bloque nuevo en esta tabla para su dueño.

| # | Tema | Estado | Qué responder |
| --- | --- | --- | --- |
| I1 | Costes reales IBKR | ⬜ | Comisiones, spreads y slippage por mercado → valores para la sección `costs` de `config/risk_limits.example.yaml` |
| I2 | Datos sin sesgo de supervivencia | ⬜ | Fuentes con empresas deslistadas y ajustes corporativos point-in-time; recomendación con coste |
| I3 | Parámetros de las 3 ★ | ⬜ | Evidencia académica sobre medias, RSI/Bollinger y momentum relativo; rangos razonables (mesetas, no picos) |
| I4 | Fichas de las estrategias 4–12 | ⬜ | Una ficha por estrategia: lógica, datos, régimen, evidencia, riesgos |
| I5 | Noticias y sentimiento | ⬜ | Fuentes por API, coste y cómo usarlas solo para ajustar riesgo |

## Decisiones que solo podéis tomar vosotros (bloquean valores, no código)

- **Capital orientativo y pérdida máxima aceptable** → hoy valores provisionales en `config/risk_limits.example.yaml`.
- **¿Se permiten cortos?** Hoy `allow_short: false` (las estrategias pueden votar SHORT, pero `risk/` no abre cortos).
- ¿Kraken para más cripto? Proveedor de nube para la fase final.

## Notas

- La rama `claude/project-thread-qrjchg` (otra versión de `data/` con pandas) **no se usa**; solo referencia para C3/I2.
- Lo que no está en esta tabla no se hace sin que Carlos o Sebastián lo pidan.
