# `strategies/`

**Dueño:** Carlos · **Revisor:** Sebastián · **Bloque:** C2 (ver `docs/TAREAS.md`)

Catálogo de +10 estrategias sobre BaseStrategy. Solo votan; nunca deciden tamaño ni envían órdenes.

Tipos de entrada y salida: `core/contracts.py`. Detalle completo en `docs/ARQUITECTURA.md`.

## Estrategias ★ (C2)

| Archivo | Clase | id | Horizonte | Idea |
| --- | --- | --- | --- | --- |
| `trend.py` | `TrendStrategy(params=None)` | `trend_v1` | MEDIUM | Cruce de medias; el canal Donchian de las velas anteriores sube o baja la confianza |
| `mean_reversion.py` | `MeanReversionStrategy(params=None)` | `mean_reversion_v1` | SHORT | RSI + Bollinger: caída extrema → LONG, subida extrema → SHORT, FLAT si hay tendencia fuerte |
| `momentum.py` | `MomentumStrategy(reader, universe, params=None)` | `momentum_v1` | MEDIUM | Ranking de rentabilidad en el universo (lee los demás activos con el `BarReader`, point-in-time) |
| `tsmom.py` | `TimeSeriesMomentumStrategy(params=None)` | `tsmom_v1` | LONG | Signos de la rentabilidad a 21/63/252 velas en el último cierre de mes; confianza baja si la volatilidad de 20 velas > 2x la de 252 |
| `panic_rebound.py` | `PanicReboundStrategy(reader, universe, vix=VIX, params=None)` | `panic_rebound_v1` | SHORT | C12: LONG en el índice tras un pico de miedo del VIX (percentil alto y subiendo rápido); lee el VIX con el `BarReader`, point-in-time; sale por tiempo |
| `seasonality.py` | `SeasonalityStrategy(params=None)` | `seasonality_v1` | SHORT | Cambio de mes: LONG del penúltimo día hábil al 3.º del mes siguiente, solo ETF/índices (lunes-viernes, sin festivos). Ojo: los costes (~12 operaciones/año) se comen buena parte de la ventaja histórica |
| `breakout.py` | `BreakoutStrategy(params=None)` | `breakout_v1` | SHORT | Ruptura del rango de 20 velas anteriores con consolidación (rango <= 5 ATR) y volumen >= 1,5x; ruptura fallida vota al revés (0,5). `squeeze_mode: 1` añade la compresión de Bollinger como segundo disparador. Grupo de tendencia (correlada con `trend_v1`); forex = FLAT |
| `earnings.py` | `EarningsStrategy(events, reader, benchmark, params=None)` | `earnings_v1` | SHORT | C21: deriva tras resultados; fechas de `events/earnings.py` (C10), reacción del precio frente a SPY con volumen (sin sorpresa del BPA); sale por tiempo |
| `pairs.py` | `PairsStrategy(reader, pairs=None, params=None, allow_short=None)` | `pairs_v1` | SHORT | C22: spread de un par FIJO (`pairs_v1_lista`): β por mínimos cuadrados, Engle-Granger sin retardos, z de 60 velas; entra con \|z\| >= 2, sale con <= 0,5, ruptura en 4 o a las 20 velas. **APAGADA:** con `allow_short: false` vota siempre FLAT ("pares desactivado: requiere cortos"). Falta aprobar las dos patas a la vez (propuesta en el PR) |

Parámetros en `config/strategies.example.yaml`; indicadores en `indicators.py`. Cada docstring explica cómo se
calculan `strength` y `confidence`.

## Versiones v2 (C8)

Las v1 no cambian (sus backtests siguen siendo reproducibles); las v2 son clases e ids nuevos con los mismos valores por defecto. Detalle y fuentes: `docs/investigacion/I3_parametros_estrategias.md`.

| Archivo | Clase | id | Novedad respecto a la v1 |
| --- | --- | --- | --- |
| `trend_v2.py` | `TrendV2Strategy(params=None, by_asset_class=None)` | `trend_v2` | Separación de medias dividida por la volatilidad (`vol_window`, `min_z`, `full_z`) en vez de `min_gap`/`full_gap` fijos |
| `mean_reversion_v2.py` | `MeanReversionV2Strategy(params=None, by_asset_class=None)` | `mean_reversion_v2` | Misma lógica (delega en la v1); solo añade parámetros por clase de activo |
| `momentum_v2.py` | `MomentumV2Strategy(reader, universe, params=None, by_asset_class=None)` | `momentum_v2` | Histéresis (`hold_fraction`, `hold_memory`, sin estado guardado) y ranking solo entre activos de la misma clase |

**Parámetros por clase de activo:** subsección opcional `by_asset_class` en la sección de una v2 de `config/strategies.example.yaml` (`crypto: {lookback: 21, skip: 0}`). Cada clase sustituye solo las claves que nombra; sin la subsección todo queda igual. Prioridad: `params` explícitos > `by_asset_class` > valores de la sección. No está activada con ningún valor: se activará tras validar (walk-forward, CPCV, meseta).

## Análisis profesional (C30)

Tres estrategias nuevas, **PROVISIONALES y APAGADAS** (no están en `default_strategies`; solo se registran en `tools/validar_todo.py` hasta que pasen la validación). Parámetros en `config/strategies.example.yaml`.

| Archivo | Clase | id | Horizonte | Idea |
| --- | --- | --- | --- | --- |
| `timeframes.py` | `MultiTimeframeStrategy(params=None)` | `multi_timeframe_v1` | MEDIUM | Semana, día y hora (los que se puedan formar con las velas recibidas): solo vota si todos apuntan al mismo lado. `timeframe_view()` sirve de filtro para otras estrategias |
| `key_levels.py` | `KeyLevelsStrategy(params=None)` | `key_levels_v1` | SHORT | Soportes/resistencias (pivotes agrupados por ATR) y zonas de volumen; LONG cerca de un soporte, SHORT cerca de una resistencia, con rebote; stop sugerido al otro lado (en `reason` y en `stop_price()`; `Signal` no lleva stop) |
| `context.py` | `SectorStrengthStrategy(reader, universe, params=None, ...)` | `sector_strength_v1` | MEDIUM | Fuerza relativa de ETF sectoriales frente a SPY; el contexto (VIX, dólar opcional, tipos con TLT) solo baja la confianza (`read_macro_context`). Dólar sin datos hoy: falta `DX-Y.NYB` en el universo |

El **tipo de mercado** (tendencia / lateral / pánico) vive en `events/regime.py` (`MarketTypeEventSource`, `STRATEGIES_BY_MARKET_TYPE`).

## Diversificación (21-12, decisión #52)

**PROVISIONALES:** están en `BUILDERS` (`engine/strategy_roster.py`) y en `tools/validar_todo.py`, así que solo votan si
pasan la validación (y tras el plazo de veto). Parámetros en `config/strategies.example.yaml`. Sesiones de Nueva York
a partir de las velas: `us_sessions.py`.

| Archivo | Clase | id | Horizonte | Idea |
| --- | --- | --- | --- | --- |
| `pullback_trend.py` | `PullbackTrendStrategy(params=None)` | `pullback_trend_v1` | SHORT | RSI(2) <= 10 con el cierre sobre la media de 200 → LONG (y al revés SHORT); sale al recuperar la media de 5; stop a 2,5 ATR |
| `opening_range.py` | `OpeningRangeStrategy(params=None)` | `opening_range_v1` | SHORT | Ruptura del rango de los primeros 30 min con volumen; solo velas intradía de EE. UU.; FLAT si vuelve a la mitad del rango o desde las 15:00 NY; stop en la mitad del rango |
| `gap_drift.py` | `GapDriftStrategy(params=None)` | `gap_drift_v1` | SHORT | Salto de apertura >= 3 % con volumen x2 (resultados/noticias): sigue el salto 3 sesiones mientras el hueco no se cierre; stop en el cierre previo |

## Baja volatilidad (25-12, decisión #56)

**PROVISIONAL:** se quedó cerca de pasar el estudio de 2012-2022 (t 2,1; hacía falta 2,4). Compite con dinero simulado
(perfil `tranquilas` de `config/paper_twin`) y solo votará en el paper de IBKR si pasa la validación.

| Archivo | Clase | id | Horizonte | Idea |
| --- | --- | --- | --- | --- |
| `low_volatility.py` | `LowVolatilityStrategy(reader, universe, params=None)` | `low_volatility_v1` | LONG | El 10 % de acciones con menos volatilidad en 252 sesiones → LONG; se revisa con cada cierre de mes; solo velas de 1 día, nunca SHORT |
