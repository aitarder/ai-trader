# `product_api/`

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S6 (ver `docs/TAREAS.md`)

API local (FastAPI) entre el motor y la app: `python -m product_api` (127.0.0.1:8765, extra `[api]`).
Rutas y reglas en el docstring de `app.py`. Lee la foto de estado y el diario que deja el motor y le manda órdenes
(kill-switch, capital) por el buzón de `engine/control.py`; nunca toca el broker. Con `API_TOKEN` en `.env` pide
`Authorization: Bearer <token>`. Pruebas: `python -m pytest tests/test_product_api.py`.

**S7e, `funcional.py` + `funcional_routes.py` + `validacion.py`:** `GET /salud`, `GET /exportar/{diario|operaciones|estadisticas}` (CSV),
`GET /diario/decision`, `GET /backtests/comparar`, `GET /informe-semanal` y `POST /informe-semanal/explicar`,
`POST|GET /validacion`; `GET /diario` admite `desde`, `hasta`, `estrategia`, `veredicto` y `resultado`.
Todo de solo lectura salvo lanzar la validación (otro proceso, nunca órdenes ni `risk/`).
Pruebas: `python -m pytest tests/test_product_api_funcional.py`.
**S7d, `aprendizaje.py`:** rutas `GET /aprendizaje`, `/aprendizaje/modelos`, `/aprendizaje/pruebas` y
`/aprendizaje/propuestas` (solo lectura: `ml_model.json`, `trial_registry.jsonl`, propuestas de `engine_ai` y el diario).
Pruebas: `python -m pytest tests/test_product_api_aprendizaje.py`.
