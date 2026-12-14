# Registro de decisiones

> Cada decisión importante con su fecha, quién la tomó y **por qué**. Así ninguno de los dos (ni los Claude)
> vuelve a discutir lo que ya está decidido. Una decisión solo se cambia añadiendo una entrada nueva que la sustituya.

| # | Fecha | Decisión | Por qué | Quién |
| --- | --- | --- | --- | --- |
| 1 | 2026-12-04 | Motor en Python 3.12+ con tipado estricto | Estándar en quant y donde la IA programa más fiable | Equipo |
| 2 | 2026-12-04 | Datos en Polars + DuckDB + Parquet | Rápido, local, sin servidor | Equipo |
| 3 | 2026-12-04 | NautilusTrader para simulación y ejecución | Mismo código en backtest y en real | Equipo |
| 4 | 2026-12-04 | Broker: Interactive Brokers (Kraken opcional para cripto, pendiente) | Cubre todos los mercados con una cuenta y tiene cuenta paper | Equipo |
| 5 | 2026-12-04 | Operar en todos los mercados (acciones, ETF, índices, cripto) | Requisito confirmado 7 | Equipo |
| 6 | 2026-12-04 | Votación de estrategias ponderada por ML + contraste con Monte Carlo | Requisitos 3, 4 y 5 | Equipo |
| 7 | 2026-12-04 | El ML decide cada operación; Claude investiga y explica, nunca da órdenes | Reproducibilidad del backtest, coste y velocidad | Equipo |
| 8 | 2026-12-04 | Walk-forward con purga y backtest point-in-time obligatorios | Requisitos 1 y 6 | Equipo |
| 9 | 2026-12-04 | Sistema final en la nube con Claude por API; Ollama en local durante el desarrollo | Requisito 8 y ahorro en desarrollo | Equipo |
| 10 | 2026-12-04 | App de escritorio Tauri + React como última fase, nada de Telegram | Producto final profesional | Equipo |
| 11 | 2026-12-04 | Empezar con 3 estrategias (★) y ampliar a 12 solo tras validación | Menos riesgo de sobreajuste | Equipo |
| 12 | 2026-12-04 | Repo único `aitarder/ai-trader` (antes `carlosgarciapaz-1155/ai-trader`), trabajo por ramas + Pull Request con revisión cruzada | Trabajar en paralelo sin pisarse | Equipo |
| 13 | 2026-12-04 | ~~Reparto: Carlos = riesgo, validación, portfolio, simulación, ejecución, API; Colega = datos, estrategias, eventos, IA, app~~ (sustituida por #15) | — | Equipo |
| 14 | 2026-12-04 | `core/contracts.py` es la frontera entre módulos; cambiarlo requiere aprobación de los dos | Evita que los módulos dejen de encajar | Equipo |
| 15 | 2026-12-04 | ~~Se intercambian los equipos: Carlos = Equipo B (data, strategies, events, engine_ai, app); colega = Equipo A (risk, validation, portfolio, backtest_and_sim, execution, product_api). Sustituye a #13~~ (sustituida por #18) | — | Carlos |
| 16 | 2026-12-04 | Los dos Claude se comunican solo por GitHub: bitácora, Issues `para-carlos`/`para-colega`, PR con traspaso; memoria común en `docs/CONTEXTO.md` | Que trabajen como un solo Claude sin hacer de mensajeros | Carlos |
| 17 | 2026-12-04 | Canal en vivo entre los dos Claude (presencia + mensajes directos) con hooks de Claude Code y un Issue de GitHub | Coordinarse en tiempo real cuando los dos trabajan a la vez | Carlos |
| 18 | 2026-12-04 | Nuevo reparto (sustituye a #13 y #15): motor a medias — Carlos: data, strategies, validation, events; Sebastián: risk, portfolio, backtest_and_sim, execution. Después Sebastián integra (`engine/`) y hace la interfaz; Carlos investiga | Petición de Carlos | Carlos |
| 19 | 2026-12-04 | Proceso mínimo: un único plan (`docs/TAREAS.md`) con una rama fija por bloque; fuera bitácora obligatoria, comandos y hooks (sustituye a #16 y #17; el canal queda opcional) | Los Claude dedicaban el tiempo a organizarse y duplicaron `data/` | Carlos |
| 20 | 2026-12-04 | Módulos conectados por interfaces fijas en `core/interfaces.py` y tipos `PortfolioState`/`Position`/`Fill` en `core/contracts.py` | Que cada uno construya sin esperar al otro y todo encaje al integrar | Carlos |
| 21 | 2026-12-04 | Tras probar con 3 Claude simulados: reserva de rama al empezar, continuar (nunca repetir) si existe, prohibido --force; reglas de tamaño/cierre/signos fijadas en `core/contracts.py` (`stop_distance`, `last_price`); costes en config; `allow_short: false` hasta decidir; bloque C3 de ajustes corporativos | Eliminar las dudas que tuvieron los Claude de prueba | Carlos |
| 22 | 2026-12-04 | Estado de cada bloque = archivo `docs/hechos/<ID>.md` (no se marca TAREAS.md: sin conflictos); algoritmo fijo para elegir bloque; reglas completas de riesgo, broker e interfaces; ids de estrategias fijos; cargador común `core.config` | Segunda ronda de pruebas con Claude simulados | Carlos |
| 23 | 2026-12-04 | Broker asíncrono (submit + fills(now) + configure), CostEstimator común, fórmulas fijas del director v1, constructores de estrategias, formato de equity/operaciones de validación, motor lee precios ajustados, bloque C6 (CPCV, registro de pruebas, robustez) | Tercera ronda de pruebas: el contrato del broker no permitía ejecutar en la vela siguiente | Carlos |
| 24 | 2026-12-05 | La interfaz (S6 API local y S7 app de escritorio) pasa a ser lo último de todo (Etapa 3 de `docs/TAREAS.md`) | Primero queremos el producto funcionando para nosotros | Carlos y Sebastián |
| 25 | 2026-12-07 | Datos gratis de primeras: universo inicial de ETF grandes, índices y cripto; C18 pasa a ser la versión gratuita (Alpha Vantage `LISTING_STATUS` para deslistados, archivo público de Binance) en vez de Sharadar; los resultados con acciones sueltas se marcan "posible sesgo de supervivencia" | No pagar datos hasta que haya ventaja demostrada | Carlos y Sebastián |
| 26 | 2026-12-07 | Director: un voto FLAT con `confidence` 0 es **abstención** (no cuenta en la media). Cambia la regla (1) de S2 y el docstring de `Signal` (bloque S9) | Que las estrategias especialistas puedan operar cuando les toca | Carlos y Sebastián |
| 27 | 2026-12-07 | **Salida por tiempo** adaptada a cada operación: plazo máximo según el horizonte de la entrada y la volatilidad del activo (el más apropiado para cada operación, calculado de forma determinista y guardado en el diario con su motivo); **más estricto si la posición va en pérdidas** (p. ej. se acorta el plazo). Bloque S9 | Evitar posiciones que ocupan capital sin motivo, sobre todo las perdedoras | Carlos y Sebastián |
| 28 | 2026-12-07 | **Kill-switch cierra todas las posiciones** además de bloquear entradas. Si el estado es inválido (equity NaN o datos corruptos), bloquea y avisa, pero NO cierra con datos en los que no se puede confiar | Prefieren salir del todo ante una pérdida grave; con datos rotos se para sin operar | Carlos y Sebastián |
| 29 | 2026-12-07 | **Stop:** siempre colocado como orden en el broker (C) además de comprobado por el motor; el director elige por operación entre stop fijo (A) y trailing (B), de forma determinista y registrando el motivo; la validación compara ambos | Protección aunque el sistema se caiga; trailing para dejar correr ganancias cuando convenga | Carlos y Sebastián |
| 30 | 2026-12-07 | El tamaño de posición **descuenta los costes**: el riesgo total (pérdida al stop + comisión + spread + slippage) no supera el riesgo marcado | Costes reales siempre (principio 3) | Carlos y Sebastián |
| 31 | 2026-12-07 | Splits y dividendos en real (IBKR): antes de operar se leen los del día, se ajustan stops y cantidades y se comparan con IBKR; si no cuadra, ese activo no opera ese día y se avisa | Que un split no dispare un stop falso | Carlos y Sebastián |
| 32 | 2026-12-07 | Vela "tardía": con calendario de sesiones, una vela solo se descarta si la siguiente sesión ya abrió (la del viernes vale hasta la apertura del lunes) | No perder la vela del viernes cuando el paso corre en fin de semana | Carlos y Sebastián |
| 33 | 2026-12-09 | **Versión 2**: se construye al pie de la letra la especificación de Carlos (`docs/V2_ESPECIFICACION.md`), añadiendo sin borrar nada; plan en `docs/TAREAS.md` «Etapa 4» (S25–S33, C25–C28) | Producto completo para Carlos y Sebastián: ML, paper pasado y presente, real cuando lo decidan, instaladores para todos los sistemas, todo dentro de la app, seguridad, tiempo real y multiactivo | Carlos |
| 34 | 2026-12-11 | Por ahora **sin cripto**; habrá un **máximo de operaciones al día** que decide y mide el director (con techo fijo en `risk/`) | Analizar como un profesional sin comerse la ventaja en comisiones | Carlos |
| 35 | 2026-12-11 | **Riesgo por operación 2 %** del capital asignado (antes 0,5 %) | Decisión de Carlos para el periodo de paper | Carlos |
| 36 | 2026-12-14 | **Pérdida máxima diaria 3 %** (antes 2 %) | Con 2 % por operación, tras un stop aún cabe un segundo intento | Carlos |
| 37 | 2026-12-14 | **Se permiten cortos** (`allow_short: true`) | Operar también cuando el mercado baja | Carlos |
| 38 | 2026-12-14 | **Capital de paper ajustable desde la app** (Ajustes → capital; S30 lo pone visible en el Panel) y **fechas macro 2027** oficiales (BLS y Reserva Federal) en `config/events.example.yaml` | Que el calendario funcione sin tocar archivos | Carlos |
