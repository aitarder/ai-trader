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
