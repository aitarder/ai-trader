# TAREAS — qué construye cada uno, en orden

> **Este es el único plan.** Cada Claude hace los bloques de su humano **en orden**, uno a la vez, siguiendo los
> pasos de `CLAUDE.md`. Un bloque está **hecho** cuando existe `docs/hechos/<ID>.md` en `main`.
> (Este archivo no se edita para marcar nada: así nunca hay conflictos entre los dos.)
> Los bloques se conectan por `core/interfaces.py` y `core/contracts.py`: cada uno se construye y se prueba **sin
> esperar al otro** (en los tests, objetos falsos para lo que aún no está en `main`).
> Configuración de cada módulo en `config/<modulo>.example.yaml`, leída con `core.config.load_config`.
> Dentro de tu módulo puedes crear los archivos auxiliares que necesites aunque no aparezcan aquí.

## Etapa 1 · El motor (los dos a la vez)

### Carlos — datos, estrategias, validación y eventos

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| C1 | `data/` datos point-in-time | `feat/data-ingesta` | (hecho) Fuentes CSV/Yahoo/CCXT, limpieza, almacén Parquet, `PointInTimeReader` (cumple `BarReader`), splits con embargo |
| C2 | `strategies/` las 3 ★ | `feat/estrategias` | Archivos sueltos (no una carpeta por familia). `trend.py` → `TrendStrategy`, id `trend_v1`, horizonte MEDIUM: cruce de medias + canal Donchian. `mean_reversion.py` → `MeanReversionStrategy`, id `mean_reversion_v1`, SHORT: RSI + Bollinger; caída extrema → LONG, subida extrema → SHORT, FLAT si hay tendencia fuerte. `momentum.py` → `MomentumStrategy`, id `momentum_v1`, MEDIUM: momentum relativo; recibe `BarReader` y universo en el constructor, usa `bars` para su propio activo y vota FLAT si el activo no está en el universo. Todas heredan de `BaseStrategy`, devuelven `Signal` con motivo (escala de `strength`/`confidence` en `core/contracts.py`), parámetros en `config/strategies.example.yaml`. Tests con velas sintéticas |
| C3 | `data/` ajustes corporativos | `feat/data-ajustes` | Splits y dividendos aplicados **point-in-time** al leer (solo con información conocida en `as_of`), como opción de `PointInTimeReader` (`adjusted=True`). Sin esto las estrategias ven un split como un desplome. Tests con un split de ejemplo |
| C4 | `validation/` métricas y walk-forward | `feat/validation` | `metrics.py` (Sharpe, Sortino, drawdown máximo, Profit Factor, expectancy, nº operaciones; netas de costes, a partir de `Fill` y curva de equity), `walk_forward.py` (ventanas con purga y embargo, reutiliza `data/splits.py`), `deflated_sharpe.py`, `report.py` (`ValidationReport` con `passed: bool` y motivos). Tests con series conocidas |
| C5 | `events/` miedo del mercado | `feat/events` | `events/fear.py`: VIX (símbolo `^VIX` con la fuente Yahoo de `data/`, `AssetClass.INDEX`) → `MarketEvent` categoría `miedo` con impacto y urgencia; `FearEventSource` cumple `EventSource`. Tests: VIX alto → evento, normal → nada |

### Sebastián — riesgo, director, simulador y broker

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S1 | `risk/` motor de riesgo | `feat/risk` | `limits.py` (valida `config/risk_limits.example.yaml`), `costs.py` (`CostModel`: comisión + medio spread + slippage desde la sección `costs`; **única fuente de costes**, la usan portfolio y el simulador), `kill_switch.py` (`KillSwitch`), `risk_engine.py` (`RiskEngine` cumple `RiskGate`). Todas las reglas (tamaño, FLAT, SHORT, redondeo, REDUCE, kill-switch, claves de `checks`) están en el docstring de `RiskVerdict`: implementarlas tal cual. Tests de cada regla |
| S2 | `portfolio/` votación + Monte Carlo | `feat/portfolio` | `director.py` → `VotingDirector` cumple `Director` (recibe `BarReader` en el constructor). v1 sin ML: voto de cada señal = signo × strength × confidence (FLAT = abstención); pesos por `strategy_id` (`trend_v1`, `mean_reversion_v1`, `momentum_v1`) y grupos de estrategias correlacionadas en `config/portfolio.example.yaml` → probabilidad. `monte_carlo.py`: bootstrap de retornos recientes con semilla fija → probabilidad de beneficio y peor caso. Probabilidad final = mínimo de las dos; por debajo del umbral → `None`. `stop_distance` = 2 × ATR / precio. Costes con `risk.costs.CostModel` (si S1 no está en `main`, objeto falso en los tests). Con posición abierta y votación en contra → propone FLAT. Tests |
| S3 | `backtest_and_sim/` simulador | `feat/simulador` | `sim_broker.py` → `SimBroker` cumple `Broker`: ejecuta en la **apertura de la vela siguiente**; `Fill.price` = esa apertura y `Fill.costs` = `CostModel` (no se cuentan dos veces); lleva cash, posiciones (con `last_price`), equity, pico y equity de inicio de día. Tests: compra, cierre FLAT, costes, nunca usa datos del futuro |
| S4 | `execution/` IBKR en paper | `feat/ibkr-paper` | `ibkr_broker.py` → `IbkrBroker` cumple `Broker` contra la cuenta **paper** de IBKR (TWS/Gateway, puerto 7497, datos en `.env`); reconcilia posiciones al arrancar. Tests con un cliente falso (sin conexión real) |

## Etapa 2 · Juntarlo todo y la interfaz (Sebastián) · Investigación (Carlos)

Cada uno empieza su Etapa 2 al acabar sus bloques de la Etapa 1. Sebastián integra lo que ya esté en `main`.

### Sebastián — integración e interfaz

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S5 | `engine/` integración | `feat/integracion` | `engine/runner.py`: para cada vela y activo → `BarReader` → estrategias → `Director` → `RiskGate` → `Broker` → `Journal` (mismo código con `SimBroker` e `IbkrBroker`); copia el estado del `KillSwitch` en `PortfolioState`. `engine/journal.py`: diario en DuckDB/JSON. `engine/backtest.py`: `python -m engine.backtest --desde 2015-01-01` lanza un backtest completo y muestra el informe de `validation/`. Guarda el kill-switch entre reinicios. Test de punta a punta con datos sintéticos |
| S6 | `product_api/` API local | `feat/api` | FastAPI: estado de la cuenta, posiciones, diario, estrategias, lanzar backtest, capital asignado, modo (simulación / semiautomático / automático) y kill-switch. Tests con el cliente de pruebas de FastAPI |
| S7 | `app/` escritorio | `feat/app` | Tauri + React con las pantallas de ARQUITECTURA (primero Panel principal, Diario y Ajustes con kill-switch) y notificaciones nativas, conectada a `product_api/` |

### Carlos — investigación

Un archivo por tema en `docs/investigacion/<ID>_<tema>.md` que termina con **"Propuesta concreta"** (qué cambiar en
código o en `config/`, con números y fuentes). Rama `docs/investigacion-<ID>`. Al terminar, igual que un bloque:
`docs/hechos/<ID>.md` + PR. Si propone código del motor, lo deja como bloque nuevo en esta tabla para su dueño.

| ID | Tema | Rama | Qué responder |
| --- | --- | --- | --- |
| I1 | Costes reales IBKR | `docs/investigacion-I1` | Comisiones, spreads y slippage por mercado → valores para la sección `costs` de `config/risk_limits.example.yaml` |
| I2 | Datos sin sesgo de supervivencia | `docs/investigacion-I2` | Fuentes con empresas deslistadas y ajustes corporativos point-in-time; recomendación con coste |
| I3 | Parámetros de las 3 ★ | `docs/investigacion-I3` | Evidencia académica sobre medias, RSI/Bollinger y momentum relativo; rangos razonables (mesetas, no picos) |
| I4 | Fichas de las estrategias 4–12 | `docs/investigacion-I4` | Una ficha por estrategia: lógica, datos, régimen, evidencia, riesgos |
| I5 | Noticias y sentimiento | `docs/investigacion-I5` | Fuentes por API, coste y cómo usarlas solo para ajustar riesgo |

## Decisiones que solo podéis tomar vosotros (bloquean valores, no código)

- **Capital orientativo y pérdida máxima aceptable** → hoy valores provisionales en `config/risk_limits.example.yaml`.
- **¿Se permiten cortos?** Hoy `allow_short: false` (las estrategias pueden votar SHORT, pero `risk/` no abre cortos).
- ¿Kraken para más cripto? Proveedor de nube para la fase final.

## Notas

- Las fases de `docs/ARQUITECTURA.md` son la hoja de ruta del producto; el orden de trabajo es el de este archivo.
- La rama `claude/project-thread-qrjchg` (otra versión de `data/` con pandas) **no se usa**; solo referencia para C3/I2.
- Lo que no está en esta tabla no se hace sin que Carlos o Sebastián lo pidan.
