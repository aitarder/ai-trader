# `events/`

**Dueño:** Carlos · **Revisor:** Sebastián · **Bloque:** C5 (ver `docs/TAREAS.md`)

Noticias, VIX, sentimiento, resultados, IPOs y geopolítica. Entrega `MarketEvent` (tipos en `core/contracts.py`).

## Hecho: miedo del mercado con el VIX (`fear.py`, C5)

`FearEventSource(reader)` cumple `EventSource`: lee el cierre diario de `^VIX` con el lector point-in-time de
`data/` y devuelve un `MarketEvent` de categoría `miedo` mientras dura un episodio de miedo (0 o 1 eventos).

- Episodio con histéresis: empieza con un cierre ≥ 25 y acaba con un cierre < 22 (PROVISIONAL, en
  `config/events.example.yaml`, sección `fear_v1`).
- `impact` = nivel del VIX (0 en 22, 1 en 40); `urgency` = velocidad de la subida frente a las 10 sesiones previas.
- `expected_direction` = `FLAT` (sirve para ajustar riesgo, no para apostar) e `instruments = ()` (todo el mercado).
- Sin leer el futuro: solo velas con `available_at <= as_of` y nunca antes del cierre oficial (16:15 Nueva York).
  Cripto y Europa usan el último cierre ya publicado. Sin datos, datos viejos (> 5 días) o corruptos → sin evento.

Datos reales:

```bash
python -m data.ingest --symbol ^VIX --asset index --source yahoo --start 2010-01-01
```

```python
from data.config import load_data_config
from data.store import BarStore, ParquetBackend, PointInTimeReader
from events.fear import FearEventSource

reader = PointInTimeReader(BarStore(ParquetBackend(load_data_config().store_path)))
FearEventSource(reader).events(as_of=ahora_utc)
```

Tests: `python -m pytest tests/test_events_fear.py`.

## Hecho: noticias en modo sombra (`news/`, C15)

`events/news/` graba noticias con `received_at`, las clasifica UNA vez con Claude Haiku y las entrega como `MarketEvent`.

- `NewsStore` (SQLite, `var/news/news.sqlite`): noticias + clasificaciones (`classified_at`, `model_id`, `prompt_version`, entrada y respuesta). Nunca se reclasifica.
- `NewsClient` (Protocol) y `FinnhubNewsClient` (gratis; clave solo en `FINNHUB_API_KEY`; sin clave devuelve `[]`; sin probar contra la API real). `record_news` pone `received_at = ahora`.
- `HaikuClassifier(llm)` con `LLMClient` (Protocol); `make_anthropic_llm()` crea el real con `ANTHROPIC_API_KEY` (sin clave → `None`). JSON validado; si no valida, queda neutral y no se reintenta. `classify_pending` para y reintenta luego si Claude no responde.
- `NewsEventSource(store, instruments, shadow=True)` cumple `EventSource`: `detected_at = max(received_at, classified_at)` (o publicación + 2 h sin llegada). En modo sombra `impact = urgency = 0`.
- Config: `news_v1` en `config/events.example.yaml`. Los tests no usan red ni la API real.

## Tipo de mercado (`regime.py`, C30)

`MarketTypeEventSource(reader)` (SPY + VIX) devuelve un `MarketEvent` de categoría `tipo_mercado` con la etiqueta `tendencia`, `lateral` o `panico` en el `event_id` (`market_type_of(event)` la saca) y, en el resumen, las estrategias que encajan (`STRATEGIES_BY_MARKET_TYPE`). Solo informa; el director puede leerlo. Parámetros PROVISIONALES: `market_type_v1` en `config/events.example.yaml`.
