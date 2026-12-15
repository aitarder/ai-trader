# Propuesta: usar las noticias de IBKR en el bot

> Propuesta para que Carlos y Sebastián decidan. **No cambia código del motor ni config.** 14 dic 2026.
> `events/` es de Carlos: si se aprueba, el lector lo programa él o se cambia el reparto en `docs/TAREAS.md`.

## Resumen

1. Hoy el bot solo lee noticias de **Finnhub** (necesita clave) y las tiene en **modo sombra**
   (`config/events.example.yaml`, `shadow: true`): se graban y se clasifican, pero no tocan el riesgo.
2. IBKR da noticias **gratis por la API**, por la misma conexión que ya usa el motor y sin claves nuevas:
   - `BRFUPDN` (Briefing.com Analyst Actions): subidas y bajadas de recomendación. Es la más útil: corta, por empresa.
   - `BRFG` (Briefing.com General Market Columns): comentario de mercado. Sirve para medir el ambiente (C5, miedo).
   - `DJNL` (Dow Jones Newsletters): aporta poco.
   - De pago y no necesarias ahora: Benzinga (`BZ`, unos 35 $/mes) y The Fly (`FLY`).
3. Antes de programar nada: `python -m tools.probar_noticias_ibkr` en la Surface dice qué proveedores ve la cuenta
   paper y cuántos titulares da cada uno. El resultado queda en `docs/pruebas/noticias_ibkr_<fecha>.md`.

## Cómo encajaría (sin romper principios)

- **Lector** `IbkrNewsClient` en `events/news/client.py`, que cumpla `NewsClient.fetch(since=)`. Por cada símbolo del
  universo: `reqHistoricalNews(conId, "BRFUPDN+BRFG+DJNL", ...)` → `NewsItem(news_id=articleId, provider=código,
  published_at=hora IBKR, headline=...)`. El cuerpo (`reqNewsArticle`) solo si el clasificador lo necesita.
- **Point-in-time:** `NewsStore` ya pone `received_at` al grabar y `NewsEventSource` usa
  `detected_at = max(received_at, classified_at)`. El histórico de IBKR es solo una caché de titulares recientes (hasta
  300 por petición): **no sirve para backtest largo**, así que hay que grabar en vivo desde ya.
- **Enganche** en `engine/live_pro.py` junto a `_finnhub_clients`, solo si el broker es IBKR y está conectado. Hay que
  reusar la conexión del motor o usar un `clientId` aparte. Los fallos no tumban el bucle (igual que ahora).
- **Riesgo:** se queda en modo sombra. `expected_direction = FLAT`: una noticia nunca abre operaciones. Si la
  validación sale bien, solo podría **frenar o reducir** (vía `portfolio/event_overlay.py`), por ejemplo no entrar en
  un valor el día de una bajada de recomendación.

## Cómo validar antes de activarlo

1. Grabar 4–8 semanas en sombra.
2. Medir el rendimiento del valor en los 1, 3 y 5 días siguientes a cada subida o bajada de `BRFUPDN`, tras costes y
   contra SPY.
3. Activar solo si la bajada anticipa caídas de forma estable (walk-forward). Si no, se queda como dato para Claude
   (explicaciones), sin efecto en el riesgo.

## Qué hay que decidir

- ¿Lo programa Carlos (es `events/`) o se reasigna?
- ¿Se reusa la conexión del motor o se usa una aparte con otro `clientId`?
- ¿Reglas fijas para `BRFUPDN` (upgrade/downgrade se leen sin IA) o todo por el clasificador?

Fuentes: [IBKR, noticias por la API](https://www.interactivebrokers.com/docs/tws-api/doc/news/introduction) ·
[IBKR, suscripciones de noticias](https://www.interactivebrokers.com/docs/market-data/popular-market-data-subscriptions/news-data)
