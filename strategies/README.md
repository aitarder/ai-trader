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
| `seasonality.py` | `SeasonalityStrategy(params=None)` | `seasonality_v1` | SHORT | Cambio de mes: LONG del penúltimo día hábil al 3.º del mes siguiente, solo ETF/índices (lunes-viernes, sin festivos). Ojo: los costes (~12 operaciones/año) se comen buena parte de la ventaja histórica |

Parámetros en `config/strategies.example.yaml`; indicadores en `indicators.py`. Cada docstring explica cómo se
calculan `strength` y `confidence`.
