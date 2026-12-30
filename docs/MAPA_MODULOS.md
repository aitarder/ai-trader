# Mapa de módulos: ¿dónde miro si algo falla?

**Para Claude:** cuando te reporten un error, **empieza aquí**. Busca el síntoma en la tabla, abre solo esos
archivos y su test, y arregla. No recorras todo el repo ni releas conversaciones antiguas salvo que esto no baste.
Si el error es de un módulo del otro humano (ver dueño), avísalo antes de tocarlo (CLAUDE.md).

Orden de una decisión (para saber qué va antes): `data/` → `strategies/` (votan `Signal`) → `portfolio/`
(director, ML, Monte Carlo → `TradeProposal`) → `risk/` (`RiskVerdict`) → broker (`backtest_and_sim/` o
`execution/`) → `engine/journal.py`. Contratos comunes en `core/contracts.py` y `core/interfaces.py`.

## 1. Por síntoma

| Síntoma | Mira primero | Luego |
| --- | --- | --- |
| Faltan velas, precios raros, Yahoo falla o devuelve vacío | `data/sources/yahoo.py`, `data/ingest.py` | `data/cleaning.py`, `data/store.py`, `engine/live.py` (`source: yahoo:1h`, retoques de Yahoo) |
| Velas en directo de Finnhub: no arrancan, se cortan, «no cuadran con Yahoo», volumen raro | `engine/live_bars.py` (cuándo se usa cada vela), `execution/finnhub_stream.py` (conexión) | `config/live` → `live_bars`, `engine_state/velas_directo.json` (lo comprobado con Yahoo), notas «velas en directo» del diario, `tests/test_engine_live_bars.py` |
| Velas de 1 h de bolsa / histórico IBKR | `data/intraday.py`, `data/sources/ibkr_history.py` | `data/sessions.py` |
| El bot no decide nada y no hay ningún error, o avisa de que no llegan velas | `engine/bar_watch.py` (yfinance se traga los fallos y devuelve una tabla vacía) | `engine/live.py` (`_late_bars`), `product_api/funcional.py` (Salud), `tests/test_engine_bar_watch.py` |
| Cripto: velas o precio en vivo | `data/sources/ccxt_source.py`, `data/sources/binance_public.py` | `execution/public_prices.py` |
| `LookAheadError` | `engine/clock.py` (`GuardedReader`) | `data/store.py`, quien leyó (estrategia / director) |
| Splits, dividendos, precio ajustado mal; «no opera hasta que IBKR lo aplique»; un valor sin velas nuevas por «precios de antes del split» | `engine/live_splits.py` (velas en vivo y qué splits se han visto), `execution/splits.py` y `IbkrBroker._detect_splits` (posición y stop), `data/corporate_actions.py` (los del CSV) | `Engine._apply_broker_splits` y `_apply_corporate_actions` en `engine/runner.py`, `engine_state/splits.json`, `backtest_and_sim/sim_broker.py`; `tests/test_engine_live_splits.py`, `tests/test_execution_splits.py` |
| Valor deslistado, universo | `data/universe.py`, `data/delisting.py` | `engine/delisting.py`, `data/listing_free.py` |
| Fecha/hora de cierre o mercado mal | `data/sessions.py`, `data/exchanges.py` | `core/market_calendar.py` |
| Festivos y cierres a las 13:00 de EE. UU.: entra con la bolsa cerrada, informe en festivo | `core/market_calendar.py` | `portfolio/trade_plan.py` (`AvoidOpenConfig`), `engine/live.py` (`market_open`), `events/live/briefing.py` |
| Una estrategia no vota o vota raro | `strategies/<nombre>.py` | `strategies/params.py` + `config/strategies.example.yaml`, `strategies/indicators.py`, `strategies/base_strategy.py` |
| El director decide raro, pesos, probabilidad | `portfolio/director.py`, `portfolio/voting.py` | `portfolio/ml_weights.py`, `portfolio/params.py` + `config/portfolio.example.yaml` |
| Una estrategia no vota / «banquillo» / mala racha | `portfolio/strategy_bench.py` (`engine_state/strategy_bench.json`) | `engine/strategy_bench_job.py`, `config/strategy_bench.example.yaml`; ver estado: `python -m engine.strategy_bench_job` |
| El voto de una estrategia pesa más o menos que antes (validación continua) | `portfolio/strategy_selection.py` (`engine_state/strategy_weights.json`) | `engine/strategy_bench_job.py` (`run_weekly_selection`), `config/strategy_selection.example.yaml` (apagada por defecto) |
| Monte Carlo (cálculo) | `portfolio/monte_carlo.py` | `product_api/charts.py` (gráfico) |
| Stop, objetivo, plan por operación, beneficio ≥ 2× riesgo | `portfolio/stops.py`, `portfolio/trade_plan.py` | `portfolio/market_context.py`, `strategies/key_levels.py` |
| Noticias/eventos cambian el riesgo | `portfolio/event_overlay.py` | `events/` (ver abajo) |
| La lista del día (escáner) sale corta, no cambia o es la de otro día | `scanner/daily.py`, `engine/realtime.py` (`RealtimeUniverse`) | `scanner/providers.py` (Yahoo por lotes), `config/scanner.example.yaml`; `engine_state/scanner.json` y «Avisos» en la pantalla Escáner |
| Apartado «Noticias» de la app (fuentes, duplicados, tipo/tono, «Explícamelo») | `product_api/noticias.py` | `app/src/views/Noticias.tsx`, `tests/test_product_api_noticias.py`; noticias del motor en `events/news/store.py` |
| Operación bloqueada o reducida por riesgo (tope por clase, rachas) | `risk/risk_engine.py` | `risk/limits.py` + `config/risk_limits.example.yaml` (`max_exposure_by_class`, `drawdown_scaling`) |
| Costes, comisión, spread, slippage | `risk/costs.py` (única fuente de costes) | `data/exchanges.py`, `tools/estudio_costes.py` (cuánto se comen por marco) |
| Cantidad redondeada, mínimo de lote | `risk/quantity.py` | `execution/ibkr_broker.py` |
| «Entrada demasiado pequeña»: no abre por el valor mínimo | `risk/risk_engine.py` (`_size`) | `risk/limits.py` (`min_trade`) + `config/risk_limits.example.yaml` (`min_trade_value`, `min_trade_capital_fraction`) |
| Tope de operaciones al día | `risk/trade_limit.py`, `portfolio/trade_budget.py` | — |
| Volatilidad objetivo | `risk/vol_target.py` | `risk/daily_history.py` (días de velas que lee) |
| Los filtros de tendencia, de mercado o de volatilidad no se aplican a un valor | `risk/entry_filters.py`, `risk/daily_history.py` | `core/bars.py` (marco de las velas), `tests/test_risk_primera_vela_del_dia.py` |
| Kill-switch no para / no se quita, orden de la app que se pierde | `risk/kill_switch.py`, `engine/control.py` (`CommandInbox`: las recogidas quedan en `commands.aplicando` hasta aplicarse) | `engine/live.py` (`run_once`, `--parar`), `engine/state.py`, `product_api/app.py` (`/kill-switch`), `app/src/components/KillSwitch.tsx`, `tests/test_engine_control_ordenes.py` |
| Órdenes a IBKR, rechazos, fills, comisión | `execution/ibkr_broker.py` | `execution/ib_async_client.py`, `execution/ibkr_client.py` |
| "sin conexión con IBKR", puerto, cuenta paper | `execution/settings.py` (`.env`), `execution/ib_async_client.py` | `servidor/GUIA_WINDOWS.md` → "Si algo va mal" |
| **Motor PARADO**, descuadre de posiciones (`ReconciliationError`); «sistema detenido, no abre posiciones» | `execution/ibkr_broker.py` (`_ensure_ready`, `_runtime_reconcile`; `_settle_past_executions`: lo ejecutado otro día), `execution/ledger.py` (`halted_reason`) | `.env` → `IBKR_IGNORAR` (lo lee `engine/live.py`); reanudar tras revisarlo: `python -m engine.live --adoptar-posiciones`; `tests/test_execution_ibkr_otro_dia.py` |
| Stops en IBKR (`TRAIL`, `STP LMT`): falta, sobra o tarda un paso; «no se pudo dejar puesto el stop en IBKR» | `execution/ibkr_broker.py` (`_manage_protective`, `_note_unprotected`; `_settle` espera las cancelaciones) | `execution/ledger.py` (`OrderRecord`: `executed`, `stop`), `tools/probar_stops_ibkr.py`, `tests/test_execution_ibkr_stops.py`, `tests/test_execution_ibkr_revision.py`; mezclas al azar de cortes, rechazos y apagones: `tests/test_execution_ibkr_caos.py` |
| «¿orden manual?», pausa tras stop que no salta, órdenes en varias ejecuciones | `engine/runner.py` (`_collect_fills`, `_reconcile_pending`) | `engine/state.py` (`PendingOrder.takes`), `tests/test_engine_fills_reinicios.py`, `tests/test_engine_caos.py` (motor entero con IBKR portándose mal) |
| Precios en directo / decisión extra entre velas | `engine/live_analysis.py`, `execution/yahoo_quotes.py` (Yahoo) o `execution/live_quotes.py` (IBKR) | `events/live/important.py` |
| El bucle en vivo no da pasos, se cuelga, se reinicia | `engine/live.py`, `engine/watchdog.py` | `engine/state.py`, `engine_state/live.lock`, `engine_state/motor.log`; ensayar un día entero sin IBKR ni red: `tests/helpers_dia_completo.py` |
| «Ya hay un motor en marcha» y no lo hay (código 3) | `engine/live.py` (`process_lock`, `_abandoned_lock`) | `engine_state/live.lock`, `tests/test_engine_live_reinicios.py` |
| La app no relanza el motor o IB Gateway, lanza dos, o no avisa | `product_api/bot_local.py` (`Supervisor`), `product_api/gateway_local.py` | `product_api/notificaciones.py` (`health_messages`), `tests/test_product_api_bot_local_reinicios.py` |
| Archivo de estado vacío o a medias tras un corte de luz, «Acceso denegado» al guardar (Windows) | `core/files.py` (lo usan todos los que guardan estado) | `data/store.py` (velas dañadas → `*.parquet.roto`), `tests/test_core_files.py` |
| Orden de un paso, pendientes, vela siguiente | `engine/runner.py` | `engine/state.py` |
| Marcador «Camino al dinero real» (cuenta de 60, igual/mejor/peor que la historia) | `product_api/marcador.py`, `config/marcador.example.yaml` (lo esperado por operación) | `app/src/views/MarcadorReal.tsx`, `tests/test_product_api_marcador.py`; la puerta de verdad es `tools/listo_para_real.py` |
| Panel semanal por estrategia (dinero mal repartido, estado o validación raros) | `product_api/panel_estrategias.py` | `app/src/views/PanelEstrategias.tsx`, `engine/strategy_roster.py` (`validation_results.json`), `tests/test_product_api_panel_estrategias.py` |
| Estrategia aprobada que no vota / vetar una | `engine/strategy_roster.py` | `engine_state/strategies_approved.json`, `tools/validar_todo.py` (la aprueba), `config/engine.example.yaml` |
| Competición de bots simulados: no avanza, un perfil no opera, resultado raro, split | `engine/competition.py` (velas, splits, reanudar, un día), `engine/paper_twin.py` (montar un perfil) | `engine_state/logs/competicion.log`, `engine_state/paper/<perfil>/punto.json`, `backtest_and_sim/sim_state.py`, `config/paper_twin.example.yaml`, `tests/test_engine_competition.py` |
| Competición: el puesto, el veredicto o las cuentas de la tabla | `engine/competition_score.py` | `engine_state/paper/clasificacion.json`, `tests/test_engine_competition_score.py` |
| La competición no se lanza de noche, o sigue viva al cerrar la app | `product_api/competicion.py` | `engine_state/paper/_listas/`, `tests/test_product_api_competicion.py` |
| Avisos en lenguaje llano, resumen diario | `engine/narrator.py` | `engine_state/avisos.jsonl`, `engine_state/informes/resumen_*.md`, `engine/paper_twin.py` |
| No vuelve a entrar tras un stop (pausa por activo o por sentido) | `engine/runner.py` (`_cooling_down`, `_direction_paused`) | `config/engine.example.yaml` → `reentry_cooldown_hours`, `direction_pause_stops`, `engine/state.py` (`stopped_out`) |
| No abre en días de resultados, o abre y no debía | `engine/runner.py` (`_earnings_blocks`), `engine/earnings_dates.py` (sin fecha de Yahoo no bloquea) | `config/engine.example.yaml` → `earnings_blackout_days`, `tests/test_engine_stop_rules.py` |
| Stop que sigue al precio tras el parcial | `engine/runner.py` (`_trail_after_partial`) | `execution/ledger.py` (`StopSpec`: mejor nivel alcanzado, nunca retrocede al reponerlo), `execution/ibkr_broker.py` (`trail_stop`), `backtest_and_sim/sim_broker.py`, `config/portfolio.example.yaml` → `partial_exits.trail_after_first` |
| El stop no se acerca al precio al ir ganando, o se acerca de más | `core/stops.py` (`TrailTighten`, la fórmula) | `engine/runner.py` (`_tighten_trail`), `execution/ibkr_broker.py` (`tighten_trail`, `_trail_too_wide`), `backtest_and_sim/sim_broker.py`, `config/portfolio.example.yaml` → `partial_exits.tighten`; `tests/test_core_stops.py` |
| Informe diario (resultado, operaciones, qué filtro frena más) | `engine/daily_report.py` | `engine/live.py` (`LiveSession.report`), `engine/runner.py` (`descarte del director`), `engine_state/informes/informe_diario_*.md`, `product_api/notificaciones.py` |
| «El ordenador del bot no da señal» (latido), avisos al móvil, demasiados avisos de Yahoo | `product_api/notificaciones.py` (`beat`; `DATA_NOTES`: fallos de datos en uno por hora) | `tests/test_product_api_red_notificaciones.py`, `engine_state/notificaciones.json` |
| Validar estrategias en GitHub, sin la Surface | `.github/workflows/validar.yml` | `config/validation_universe_acciones.example.yaml`, `tools/validar_todo.py` |
| Un valor sale en «datos viejos, hoy no operan» y Yahoo sí tiene su vela | `engine_state/motor.log` (busca «velas descartadas de»: qué vela se tiró y por qué), `data/cleaning.py`, `data/models.py` (`RawBar.problems`) | `data/sources/yahoo.py` (`day_range`: la vela diaria de hoy con la apertura o el cierre un pelo fuera del rango), `engine/live.py` (`stale_assets`, `DAILY_TRIES`) |
| Con velas de 1 día: no decide tras el cierre, repite pasos con la bolsa cerrada o la orden de la apertura va sin stop | `engine/live.py` (`LiveSession.wants_daily_step`, `opening_pause`), `engine/runner.py` (`last_decided`, `_late_reason`, `_entry_at`) | `config/live.example.yaml` → `realtime.scanner_timeframes`, `engine/bar_watch.py`, `tests/test_engine_live.py`, `tests/test_engine_late_candle_calendar.py` |
| Las velas (15 min, 30 min, 1 h, 1 día) de una operación faltan o salen mal | `product_api/velas.py`, `engine/journal.py` (`velas`, `frame_at`) | `engine/live.py` (`LiveConfig.source_of`), `engine/timeframes.py`, `app/src/components/ui.tsx` (`VelasPill`), `tests/test_product_api_velas.py` |
| Diario mal o vacío; la app va más lenta cuanto más crece | `engine/journal.py` (`JournalReader`), `product_api/diario.py` (un solo lector para toda la app) | `engine_state/journal.jsonl`, `tests/test_engine_journal_reader.py` |
| Operaciones cerradas / resultado neto | `engine/trade_ledger.py` | `product_api/stats.py` |
| El ML no reentrena o no aprende de un activo, o su cuenta volvió a cero al cambiar de velas | `engine/ml_train.py` (`ml_config`, `learns_from`: cada tipo de velas, su modelo y sus operaciones), `engine/live.py` (`journal_reader`: velas de lo que ya salió de la lista) | `portfolio/ml_weights.py`, `engine_state/ml_model.json` (`ml_model_1d.json` con velas de 1 día), `config/ml.example.yaml` |
| Backtest falla o da resultados raros | `engine/backtest.py`, `backtest_and_sim/sim_broker.py` | `engine/runner.py`, `config/engine.example.yaml` |
| Validación (walk-forward, CPCV, Sharpe deflactado) | `validation/report.py`, `validation/walk_forward.py` | `validation/cpcv.py`, `validation/deflated_sharpe.py`, `validation/robustness.py`, `tools/validar_todo.py` |
| VIX, miedo, put/call, régimen | `events/fear.py`, `events/put_call.py`, `events/crypto_fear.py`, `events/regime.py` | `events/_cache.py` |
| Tipo de mercado (tendencia/lateral/pánico) no pondera, pesos por tipo | `portfolio/market_context.py`, `portfolio/regime_weights.py`, `engine/market_type_feed.py` (SPY y VIX diarios en `<almacén>/contexto_1d`) | `tools/estudio_regimen.py`, `config/portfolio` → `market_type` |
| Resultados empresariales (Finnhub) | `events/earnings.py` | `strategies/earnings.py` |
| Noticias en directo, clasificador | `events/news/`, `events/live/poller.py` | `events/live/rules.py`, `engine/live_pro.py`, `tools/probar_noticias_ibkr.py` (qué noticias da IBKR), `tools/estudio_noticias.py` (si los BRFUPDN anticipan algo), `tools/estudio_directivos.py` (si lo hacen las compras de directivos) |
| Informe antes/después de la sesión | `events/live/briefing.py`, `engine/live_pro.py` | `engine_state/informes/` |
| Claude falla, gasta mucho o «presupuesto del mes agotado» (chat, laboratorio, y noticias e informes del motor) | `engine_ai/client.py` (`SpendLedger`, `EngineSpendMeter`), `engine_ai/lab.py` | `config/engine_ai.example.yaml`; `engine_state/engine_ai_spend.json` (app) y `engine_ai_spend.motor.json` (motor): el límite suma los dos |
| La API no arranca / error 4xx-5xx | `product_api/app.py` (rutas en su docstring) | `product_api/__main__.py`, `engine_state/panel.log` |
| Una pantalla de la app sale mal | `app/src/views/<Pantalla>.tsx` | `app/src/lib/api.ts` → ruta de la API (tabla 3); sus tests en `app/tests/` (`npm test` dentro de `app/`) |
| La app en blanco, «La app ha tenido un fallo» o «Esta pantalla ha tenido un fallo» | `app/src/Root.tsx`, `app/src/components/ErrorBoundary.tsx` | `app/src/lib/settings.tsx` (ajustes guardados), `app/tests/app.test.tsx` |
| Una casilla de número entiende otra cosa (1,5 → 15) | `app/src/components/NumberInput.tsx`, `app/src/lib/numbers.ts` | `app/tests/numeros.test.tsx` |
| Gráfico con la hora, el zoom o los dibujos mal en velas de menos de un día | `app/src/lib/velas.ts`, `app/src/lib/analisisPrimitive.ts` | `app/src/views/Graficos.tsx`, `app/tests/graficos.test.tsx` |
| La app solo enseña datos de demo | `app/src/lib/api.ts`, `app/src/lib/demo*.ts` | `product_api/app.py` |
| Asistente de primer arranque, claves | `product_api/conexiones.py`, `conexiones_routes.py` | `app/src/views/Asistente.tsx` |
| La app no abre en el móvil / «Conectar mi móvil» | `product_api/tailscale_app.py` (`TeamListener`), `bot_local_routes.py` (`watch_team_listener`), `app.py` (`find_web_dir`) | `app/src/views/BotLocal.tsx` (`MovilSeccion`), `app/src/components/MobileNav.tsx`, `tests/test_product_api_panel_remoto.py` |
| Modo equipo, usuarios, notas, Tailscale | `product_api/equipo.py`, `equipo_routes.py` | `app/src/views/Equipo.tsx`, `servidor/GUIA_EQUIPO.md` |
| App instalada (Tauri) no arranca su servidor, o no lo relanza si se cae | `product_api/sidecar.py`, `app/src-tauri/src/lib.rs` (`servidor_caido`) | `core/paths.py` (`AI_TRADER_HOME`), `.github/workflows/app-instaladores.yml` |
| El instalador de Windows no puede sustituir `servidor-app.exe` («Error opening file for writing») | `app/src-tauri/windows/hooks.nsh` | `app/src-tauri/src/lib.rs` (`servidor_caido`), `tests/test_product_api_instalador.py` |
| El disco se llena de carpetas `_MEI*` en la carpeta temporal | `product_api/limpieza.py` | `product_api/sidecar.py`, `tests/test_product_api_limpieza.py` |
| Config no se carga / clave desconocida | `core/config.py` | `config/<nombre>.example.yaml` y el `params.py`/`settings.py` del módulo |
| Instalar o arrancar en local | `tools/instalar.py`, `tools/arrancar.py` | `Instalar.*`, `Arrancar.*`, `arrancar.sh` |
| CI en rojo | `.github/workflows/ci.yml` | el test que falla: `tests/test_<modulo>_*.py` (trabajo `checks`) o `app/tests/*.test.tsx` (trabajo `app`) |

## 2. Surface (Windows, donde corre el paper)

- Guía y tabla de fallos: `servidor/GUIA_WINDOWS.md` → **"Si algo va mal"**.
- Scripts: `servidor/windows/motor.bat` (log `engine_state\motor.log`), `panel.bat` (log `engine_state\panel.log`),
  `preparar_windows.ps1` / `Preparar_servidor_Windows.bat` (preparar), `preparar_panel.ps1` / `Ver_panel.bat`
  (panel remoto en Mac/móvil).
- Motor en vivo: `engine/live.py` + `engine/watchdog.py`. IBKR: IB Gateway en `C:\Jts\ibgateway`, puerto 4002 (paper).
- Primero pide o lee las últimas líneas de `motor.log`: casi siempre dicen el módulo.

Otros servidores (Linux/Docker): `servidor/GUIA_SERVIDOR.md`, `docker-compose.yml`, `arrancar_motor.sh`, `bot.sh`.

## 3. Pantalla de la app → ruta de la API → módulo

| Pantalla (`app/src/views/`) | Ruta | Módulo de `product_api/` |
| --- | --- | --- |
| `Panel`, `Posiciones`, `Diario`, `Graficos` | `/estado`, `/posiciones`, `/diario`, `/curva`, `/velas` | `app.py`, `charts.py` |
| `MarcadorReal` (en el Panel) | `/marcador` | `marcador.py` |
| `Estadisticas` | `/estadisticas` | `stats.py` |
| `MonteCarlo` | `/montecarlo`, `/montecarlo/activo` | `charts.py` |
| `Backtests`, `Comparar` | `/backtests`, `/backtests/comparar` | `app.py`, `funcional_routes.py` |
| `Competicion` | `/competicion` | `competicion.py` → `engine/competition.py` |
| `Validacion` | `/validacion` | `validacion.py` → `tools/validar_todo.py` |
| `Estrategias` | `/estrategias`, `/estrategias/semanal` | `app.py`, `panel_estrategias.py` |
| `Aprendizaje` | `/aprendizaje*` | `aprendizaje.py` |
| `Chat` | `/chat` | `chat.py` (la conversación la guarda `app/src/lib/chat.ts`) |
| `Salud`, `InformeSemanal`, `DecisionExtra` | `/salud`, `/informe-semanal`, `/diario/decision` | `funcional.py`, `funcional_routes.py` |
| `Equipo`, `Acceso` | `/equipo/*` | `equipo.py`, `equipo_routes.py` |
| `Asistente`, `Ajustes` | `/conexiones*`, `/capital`, `/modo` | `conexiones*.py`, `app.py` |
| `Alertas` | (en la app) | `app/src/lib/alerts.ts`, `notify.ts` |

## 4. Archivos de estado (no están en git; `engine_state/` bajo `AI_TRADER_HOME` o el repo)

`journal.jsonl` (diario) · `engine_state.json` (estado tras reinicio) · `status.json` (foto para la API) ·
`commands.jsonl` / `commands.aplicando` (órdenes de la API al motor) · `live.lock` · `ml_model.json` / `ml_model_1d.json` ·
`trial_registry.jsonl` · `lab/proposals.jsonl` · `engine_ai_spend.json` · `informes/` · `motor.log` / `panel.log` (Windows).

## 5. Dueños

Carlos: `data/`, `strategies/`, `validation/`, `events/`. Sebastián: `risk/`, `portfolio/`, `backtest_and_sim/`,
`execution/`, `engine/`, `engine_ai/`, `product_api/`, `app/`, `servidor/`, `tools/`. `core/`: de los dos (avisar en el PR).

Si añades o mueves un módulo, actualiza este mapa en el mismo PR.
