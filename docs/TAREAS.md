# TAREAS — qué construye cada uno, en orden

> **Este es el único plan.** Cada Claude hace los bloques de su humano **en orden**, uno a la vez, siguiendo los
> pasos de `CLAUDE.md`. Un bloque está **hecho** cuando existe `docs/hechos/<ID>.md` en `main`.
> (Este archivo no se edita para marcar nada: así nunca hay conflictos entre los dos.)
> Los bloques se conectan por `core/interfaces.py` y `core/contracts.py`: cada uno se construye y se prueba **sin
> esperar al otro** (en los tests, objetos falsos para lo que aún no está en `main`).
> Configuración de cada módulo en `config/<modulo>.example.yaml`, leída con `core.config.load_config`.
> Dentro de tu módulo puedes crear los archivos auxiliares que necesites aunque no aparezcan aquí.




## Estado a 14 de diciembre (para continuar si se corta la conversación)

**En `main`:** todo hasta S37 (gráfico analizado), S25 (instaladores Windows/Linux/Mac Intel, enlace fijo
`releases/tag/app-ultima`), S27 (seguridad), S34–S36 (análisis en directo, director con tope, conexión al motor),
C29–C30 y decisiones #34–#38 (sin cripto, 2 % por operación, 3 % diario, cortos sí, capital desde la app, fechas macro).

**En marcha (ramas reservadas; si la rama no tiene `docs/hechos/<ID>.md`, está a medias: continuar desde su `git log`):**

| ID | Rama | Qué |
| --- | --- | --- |
| C25 + C26 | `feat/escaner-multiactivo` | Escáner del universo completo de EE. UU. (rotación: ~100 en directo, resto por tandas) y multiactivo |
| S29 | `feat/motor-tiempo-real` | Motor en tiempo real con la lista del escáner; **revisar a fondo el sistema de velas** (sesión NY, horario de verano, festivos, nunca vela a medias) y los cortos con stops en IBKR |
| S30 | `feat/pantallas-v2` | Mercado en vivo, Escáner, Cartera, Riesgo, Paper frente a real, informes y capital en el Panel |
| S28 | `feat/equipo-v2` | Encontrar el bot por Tailscale y notificaciones en ordenador y móvil |
| C27 + C28 | `feat/ml-filtro` | ML que filtra señales y selección automática de estrategias |
| S31 + S32 + S38 | `feat/ejecucion-paper-doble` | Órdenes limitadas, paper doble con informe semanal y salidas parciales |
| S33 | `feat/modo-real` | Dinero real con confirmación de los dos (apagado) + `Signal.suggested_stop` + manifiesto en el instalador |

**Después:** fusionar todo, revisión de fallos de punta a punta, instalador nuevo (se publica solo al fusionar en
`main`) y `docs/GUIA_SEBAS.md` con el tutorial completo.

## Etapa 4 · Versión 2 (especificación de Carlos del 9 dic: `docs/V2_ESPECIFICACION.md`)

**Reglas:** se implementa al pie de la letra lo que dice `docs/V2_ESPECIFICACION.md`; todo se **añade** sin borrar
ni romper nada (lo de hoy sigue funcionando igual si no se activa lo nuevo); gratis salvo que se indique. Orden por
fases: dentro de cada fase los bloques de Carlos y de Sebastián pueden ir a la vez. El **modo real (S33)** se
construye pero queda **apagado** hasta que los dos lo activen tras validación y paper.

### Fase 1 · App e instaladores (puntos 6, 7 y 8)

| ID | Dueño | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- | --- |
| S25 | Sebastián | Instaladores completos para Mac y Linux + actualizaciones | `feat/instaladores-todos` | Como S22 (Windows): `.dmg` de Mac con motor y API dentro, **AppImage** y `.deb` de Linux, todos construidos en Actions; al abrir arranca el motor y va a la app. Actualizador de Tauri con **actualizaciones firmadas** (clave en secretos de GitHub). Guía «Instalar» con un apartado por sistema |
| S26 | Sebastián | Asistente de primer arranque y claves en el llavero | `feat/asistente-inicio` | Pantalla nueva que se abre la primera vez (y desde Ajustes): cuenta del equipo, dónde corre el bot (este ordenador / el del equipo), IBKR paper, IA (Claude u Ollama), Finnhub y Alpha Vantage, «Probar conexión» con tick verde. Secretos **cifrados en el llavero del sistema** (plugin de Tauri); el `.env` actual sigue funcionando |
| S27 | Sebastián | Seguridad (antihacking y antivirus) | `feat/seguridad-app` | Bloqueo de la app con PIN; llaves por usuario revocables desde la app; bloqueo tras intentos fallidos; comprobación de integridad de los archivos al arrancar; en CI `pip-audit`, `npm audit` y **análisis ClamAV** de cada instalador antes de publicarlo. Firma de pago: opcional, documentada |

### Fase 2 · Equipo (punto 5)

| ID | Dueño | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- | --- |
| S28 | Sebastián | El mismo bot en todos los aparatos sin configurar a mano | `feat/equipo-v2` | Sobre S23 y el panel remoto: desde el asistente, conectar al bot del equipo por Tailscale (detecta el servidor y la IP solo), usuario de cada uno, paper **y** real visibles para los dos en directo, versión móvil; **notificaciones** en ordenador y móvil (operaciones, alertas, errores) |

### Fase 3 · Mercado en vivo y todos los activos (puntos 9, 10 y 11)

| ID | Dueño | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- | --- |
| C25 | Carlos | Escáner diario del mercado entero | `feat/escaner` | Cada mañana revisa miles de acciones y ETF de EE. UU. (escáner de IBKR + datos del día anterior) y elige ~100 por oportunidad y liquidez, dentro del límite de líneas de datos; rotación durante el día si aparece algo mejor. Registro de qué eligió y por qué |
| C26 | Carlos | Universo multiactivo | `feat/universo-multiactivo` | ETF de bonos, oro, materias primas, inmuebles y otros países; acciones europeas; más cripto; futuros micro y divisas preparados pero **apagados** hasta decidir. Cada uno con sus costes y su sesión; cada activo nuevo pasa validación antes de operar |
| S29 | Sebastián | Motor en tiempo real multiactivo | `feat/motor-tiempo-real` | Datos en directo gratis de IBKR (Cboe One + IEX) para la lista del escáner, sin pasar de las líneas permitidas; decide al cierre de cada vela de cada activo; mismo riesgo y mismas reglas |
| S30 | Sebastián | Pantallas nuevas | `feat/pantallas-v2` | Mercado en vivo (precio, voto de cada estrategia, decisión y motivo), Escáner, Cartera (posiciones, ganancia, stop), Riesgo («cuánto podría perder en un mal día», límites), Paper frente a real. Sin quitar ninguna pantalla |

### Fase 4 · Bot más rentable (puntos 1, 2 y 4)

| ID | Dueño | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- | --- |
| C27 | Carlos | ML que filtra señales | `feat/ml-filtro` | Modelo que estima la probabilidad de que cada señal gane tras costes (meta-labeling, point-in-time, reentreno periódico, **versiones guardadas** y vuelta atrás); se suma al director de S20 sin sustituirlo |
| C28 | Carlos | Selección automática de estrategias | `feat/seleccion-estrategias` | Validación continua: quita peso a las que dejan de aprobar y se lo da a las que ganan, con motivo registrado |
| S31 | Sebastián | Ejecución barata | `feat/ejecucion-limitada` | Órdenes limitadas en vez de a mercado, evitar la apertura, órdenes al cierre para las diarias; se mide el ahorro frente a hoy |
| S32 | Sebastián | Paper doble e informe semanal | `feat/paper-doble` | Paper en IBKR **y** paper interno con precios reales a la vez (varias versiones del bot sin pisarse); paper en el pasado desde la app («Probar»); informe semanal «presente frente a backtest» |

### Fase 5 · Dinero real (punto 3)

| ID | Dueño | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- | --- |
| S33 | Sebastián | Modo dinero real | `feat/modo-real` | Interruptor «Dinero real» con **confirmación de los dos**, tope de capital y pérdida máxima, solo estrategias aprobadas, escalado gradual, «parar todo» siempre visible. Se entrega **apagado**: la cuenta real sigue bloqueada hasta que los dos lo activen |

### Fase 3b · Analizar como un trader profesional, sin parar (pedido de Carlos, 11 dic)

| ID | Dueño | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- | --- |
| S34 | Sebastián | Análisis en directo y disparadores | `feat/analisis-directo` | Precios en directo de IBKR (gratis) para el universo; además de la decisión de cada vela, **disparadores** entre velas (salto brusco, volumen anormal, noticia importante de C29) que piden una decisión extra. Sin cripto por ahora (decisión #34) |
| C29 | Carlos | Noticias en directo y calendario | `feat/noticias-directo` | Noticias de Finnhub casi en tiempo real, clasificadas por importancia y sentido por activo (sin mirar el futuro); calendario de datos macro y resultados: no abrir justo antes y bajar riesgo esos días. Informe con Claude antes de la apertura y al cierre (solo explica). Amplía `events/` sin duplicar `earnings.py` ni `regime.py` |
| C30 | Carlos | Análisis profesional | `feat/analisis-pro` | Varios plazos a la vez (semana, día, hora), tipo de mercado (tendencia, lateral, pánico) para elegir estrategias, niveles clave (soportes, resistencias, volumen), contexto (VIX, dólar, tipos) y fuerza relativa por sectores. Como estrategias o datos nuevos; cada una pasa validación |
| S35 | Sebastián | Director con tope diario y gestión profesional | `feat/director-gestion-pro` | **Máximo de operaciones al día decidido y medido por el director** (según la ventaja neta de costes que va midiendo) con un techo fijo en `risk/` que nunca se pasa; plan por operación con entrada, stop y objetivo y **beneficio esperado ≥ 2 veces el riesgo**; tamaño según volatilidad, salidas parciales, evitar la apertura; **riesgo por operación 2 %** (decisión #35) revisando que cuadre con los demás límites |

### Fase 3c · Análisis dibujado en el gráfico (vídeo de Carlos, 14 dic)

| ID | Dueño | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- | --- |
| S37 | Sebastián | Botón «Analizar este gráfico» | `feat/grafico-analizado` | Como en el vídeo (estilo LuxAlgo Quant): en Gráficos (y en el móvil por el panel remoto), un botón y un chat «Analiza mi gráfico» que **dibuja** sobre las velas los niveles clave y zonas de liquidez (C30), la idea de operación del director con entrada, stop y objetivo en cajas verde y roja (plan de S35), el camino esperado (mediana de Monte Carlo) y el tipo de mercado. Los dibujos los calcula el motor (determinista, reproducible); Claude solo los explica en texto y nunca da órdenes |

**Decisiones que necesita la Versión 2:** capital y pérdida máxima para el real; cortos sí/no; umbrales de aprobado;
futuros (paquete de datos) sí/no; firma de pago sí/no; cómo funcionan los modos semiautomático y automático.

## Estado a 8 de diciembre (manda sobre las secciones de estado más antiguas)

- **Todo el código planificado está en `main`** salvo lo de abajo: C1–C23, I1–I5, S1–S21 (con S15b), S6, S7, S7b–S7e, V1 y X1 (`run_backtest(strategies=…)` e `Instrument.instrument_id`). PR 90 (servidor en casa), 92 (precios en vivo gratis) y 101 (bot en Windows sin borrar nada) fusionados. Abierto: PR 102 (30 s para conectar con IB Gateway; pulsar Merge).
- **Pendiente de hacer (personas, no código):** ejecutar la validación con datos reales (`python -m tools.validar_todo --descargar --estrategias trend_v1 --rapido`); datos en vivo para la cuenta paper (compartir datos de mercado con la paper o cerrar la sesión real en otros dispositivos); repetir el STP LMT en cripto; probar `ibkr:1h` (C23) contra la paper; probar en la app de escritorio S7d y S7e (exportar CSV dentro de Tauri).
- **Propuestas sin bloque:** C24 validación en 1 h (antes de operar con velas de 1 h); aprobación conjunta de las dos patas de pares (`core/`, solo si se permiten cortos); calendario de festivos y cierres anticipados; guardar en el diario la probabilidad de votación y de Monte Carlo como campos propios (hoy la app las saca del texto).
- **Decisiones abiertas:** cómo funcionan los modos *semiautomático* y *automático* de la app (hoy solo se aplica *simulación*); cortos sí/no (desbloquea C22); capital orientativo y pérdida máxima; umbrales de aprobado de `validation/`; nube; Kraken.
- **Periodo de paper:** en marcha desde el 7 dic; 3 meses → hacia el 7 de marzo de 2027. Después, real con poco capital.
- **Dónde corre el motor (desde el 8 dic):** en la **Surface Pro 7 de Sebastián**, siempre encendida y con Windows, siguiendo `servidor/GUIA_WINDOWS.md` (IB Gateway + IBC + motor como tareas al iniciar sesión). El bot del Mac está parado: **solo debe operar la Surface**. Detalle del montaje en `docs/pruebas/2026-12-08_surface.md`. (Oracle Cloud gratis rechazó el registro; Hetzner y Ubuntu en casa quedan como alternativas en `servidor/`.)


### Bloques nuevos del 8 de diciembre (pedidos por Carlos; regla: **no borrar nada de lo hecho, solo añadir**)

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S22 | Instalador `.exe` de Windows con todo dentro | `feat/instalador-windows` | Un solo instalador: app Tauri + API y motor Python empaquetados con PyInstaller como *sidecar*; al abrir la app arranca la API por detrás y muestra la app directamente (sin carpetas ni Python). Datos del usuario en `%APPDATA%\AI Trader`. Construido y probado en GitHub Actions. Los instaladores y scripts actuales se mantienen |
| S23 | Modo equipo | `feat/equipo` | Un motor compartido y los dos conectados a la vez desde su app vía **Tailscale**: usuarios con token (`TEAM_USERS`), `python -m product_api --host`, presencia (quién está conectado), registro de actividad (quién hizo qué), notas compartidas ligadas a decisiones, backtests, estrategias o activos; pantalla "Equipo", "Servidor del equipo" en Ajustes y botón "Nota". Guía `servidor/GUIA_EQUIPO.md`. Sin configurar, todo igual que hoy |

### Bloque nuevo del 9 de diciembre (pedido por Sebastián: «que opere durante toda la sesión»)

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S24 | `engine/` + `tools/` operar con velas de 1 h toda la sesión | `feat/operar-intradia` | `config/live.example.yaml` en `yahoo:1h` (C23) con almacén propio `store_path: data_store/bars_1h`: una decisión por hora de sesión. El motor no arranca si un almacén mezclaría velas diarias y de 1 h de un activo. La API lee el almacén del motor. `python -m tools.validar_todo --marco 1h` valida las mismas estrategias con velas de 1 h (`ibkr:1h` por defecto; Yahoo no llega al tramo de desarrollo). Cubre la propuesta C24 desde `tools/` sin tocar `validation/` ni `strategies/` (Carlos: si prefieres otra cosa, dilo en el PR). Guía en `servidor/GUIA_WINDOWS.md`. Tests |

Si una conversación se corta a medias: la rama de cada bloque tiene el trabajo subido commit a commit; seguir desde su `git log`.

## Estado a 7 de diciembre por la noche (manda sobre las secciones de estado más antiguas)

> Para el Claude de Carlos y el de Sebastián: esto es lo que hay **en `main`** ahora. Lo que manda sigue siendo
> `docs/hechos/<ID>.md`.

- **Motor completo en `main`:** Etapa 1 (C1–C6, S1–S5), investigación I1–I5, Etapa 2b (C7–C22, S8–S18; C22 *pares*
  apagada hasta permitir cortos) y Etapa 2c (S19 operar en paper cada sesión, S15b script de stops en IBKR paper,
  S20 director con ML, S21 laboratorio con Claude).
- **Interfaz en `main` (adelantada por Sebastián):** S6 API local (`python -m product_api`), S7 app de escritorio
  Tauri + React (`app/`, instaladores Mac/Windows desde Actions → "Instaladores de la app") y S7b estadísticas del
  agente y chat con Claude dentro de la app. Guía en `app/README.md`.
- **Interfaz ampliada (S7c, PR 85):** gráficos de velas estilo TradingView con entradas, salidas, stops e
  indicadores; Monte Carlo de la cuenta y de cada activo; backtests guardados e informes de validación; chat con
  Claude o con un modelo local (Ollama u otro compatible con OpenAI, `AI_PROVIDER` en `.env`). La API sirve la app en
  http://127.0.0.1:8765. Paquete descargable: `EMPEZAR_AQUI.md`, `Instalar`/`Arrancar` (.command/.bat/.sh) y
  `ai-trader.zip` en la Release «ultima» (se rehace con cada push a `main`).
- **IBKR en la práctica (PR 87 y 89):** si IBKR no da precio en vivo, el motor usa datos diferidos y, si tampoco,
  el último cierre del histórico. Posiciones que ya había en la cuenta y no son del sistema: `--ignorar NVDA` o
  `IBKR_IGNORAR=NVDA` en `.env` (no entran en el libro ni en el capital; el sistema no las toca). `--adoptar-posiciones`
  existe pero no conviene con posiciones mayores que el capital. Un descuadre al arrancar sale con código 4.
  `data_store/corporate_actions.csv` se crea vacío la primera vez.
- **S15b superada el 7 dic** (PR 88): TRAIL en SPY y STP LMT en AAPL aceptadas y canceladas, "TODO BIEN"
  (`docs/pruebas/S15b_2026-12-07.md`). Falta repetir el STP LMT en cripto cuando la paper tenga datos de cripto.
- **Bot en marcha en paper desde el 7 dic por la noche, en el Mac de Sebastián:** IB Gateway paper (cuenta
  DUR933797, puerto 4002), `python3 -m engine.live --bucle --ignorar NVDA` (la cuenta paper ya tenía 1000 NVDA de
  antes). La cuenta real de Sebastián tiene una sesión abierta en otro dispositivo, así que IBKR no da datos a la
  paper (errores 10197 y 162): el motor decide con las velas de Yahoo de `data_store` y valora con el último cierre.
- **Cómo se instaló de verdad en el Mac** (sin git): bajar el ZIP de GitHub y descomprimirlo, copiar `.env` de la
  carpeta anterior (`IBKR_PORT=4002`, `IBKR_ACCOUNT=DU…`), `pip3 install -e ".[ibkr]"` dentro de la carpeta (no hay
  `requirements.txt`; todo está en `pyproject.toml`) y `python3 -m engine.live --bucle --ignorar NVDA`. Prueba de
  stops: `python3 -m tools.probar_stops_ibkr --stplmt-accion AAPL --precio 350`. App: `python3 -m product_api` y
  abrir http://127.0.0.1:8765 (o `Arrancar.command`, que hace las dos cosas).
- **Pendiente de Sebastián (siguiente sesión):**
  - Precios en vivo gratis para la paper (cerrar la sesión real en otros dispositivos o compartir datos con la
    paper en IBKR): lo mira el 8 dic a las 02:00 (hora de Canarias).
  - Servidor en casa: una Microsoft Surface con Ubuntu Server con IB Gateway + IBC + motor en Docker (Oracle Cloud
    Free rechazó la cuenta). PR 90 (`feat/servidor-nube`, carpeta `servidor/`) espera el Merge de Sebastián.
  - (Arreglado el 7 dic) El flujo "Instaladores de la app" salía en rojo en cada push: su YAML era inválido (un
    `: ` sin comillas en `releaseBody`). Sigue lanzándose solo a mano (Actions → Run workflow).
- **Validación con datos reales (V1):** `python -m tools.validar_todo --descargar` en un PC con internet.
- **Propuesta para Carlos:** C23 velas intradía de bolsa (ver Etapa 2c). Siguen sin bloque: `strategies=` en
  `run_backtest`, aprobación conjunta de las dos patas de pares (`core/`) e `id` permanente en `Instrument`
  (`core/`).
- **Modos de la app:** solo *simulación* se aplica; *semiautomático* y *automático* se guardan pero el motor aún no
  los tiene (decidir cómo deben funcionar antes de construirlos).
- **Decisiones abiertas** (no las decide ningún Claude): cortos sí/no (desbloquea C22), capital orientativo y
  pérdida máxima, proveedor de nube, Kraken, umbrales de aprobado de `validation/` y las de la lista del final.

## Etapa 1 · El motor (los dos a la vez)

### Carlos — datos, estrategias, validación y eventos

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| C1 | `data/` datos point-in-time | `feat/data-ingesta` | (hecho) Fuentes CSV/Yahoo/CCXT, limpieza, almacén Parquet, `PointInTimeReader` (cumple `BarReader`), splits con embargo |
| C2 | `strategies/` las 3 ★ | `feat/estrategias` | Archivos sueltos (no una carpeta por familia). `trend.py` → `TrendStrategy`, id `trend_v1`, horizonte MEDIUM: cruce de medias + canal Donchian. `mean_reversion.py` → `MeanReversionStrategy`, id `mean_reversion_v1`, SHORT: RSI + Bollinger; caída extrema → LONG, subida extrema → SHORT, FLAT si hay tendencia fuerte. `momentum.py` → `MomentumStrategy`, id `momentum_v1`, MEDIUM: momentum relativo; recibe `BarReader` y universo en el constructor, usa `bars` para su propio activo y vota FLAT si el activo no está en el universo. Constructores: `TrendStrategy(params=None)`, `MeanReversionStrategy(params=None)`, `MomentumStrategy(reader, universe, params=None)` (`params=None` = leer `config/strategies.example.yaml`). Todas heredan de `BaseStrategy`, devuelven `Signal` con motivo (escala de `strength`/`confidence` en `core/contracts.py`), parámetros en `config/strategies.example.yaml`. Tests con velas sintéticas |
| C3 | `data/` ajustes corporativos | `feat/data-ajustes` | Splits y dividendos aplicados **point-in-time** al leer (solo con información conocida en `as_of`), como opción de `PointInTimeReader` (`adjusted=True`). Sin esto las estrategias ven un split como un desplome. Tests con un split de ejemplo |
| C4 | `validation/` métricas y walk-forward | `feat/validation` | `metrics.py` (Sharpe, Sortino, drawdown máximo, Profit Factor, expectancy, nº operaciones; netas de costes, a partir de `Fill` y curva de equity), `walk_forward.py` (ventanas con purga y embargo, reutiliza `data/splits.py`), `deflated_sharpe.py`, `report.py` (`ValidationReport` con `passed: bool`, `reasons` y métricas; lo usan S5 y la API). Curva de equity = `Sequence[tuple[datetime, float]]`; una operación = de posición 0 a posición 0. `periods_per_year` por clase de activo en `config/validation.example.yaml` (252 bolsa, 365 cripto; cartera mixta: 365 con equity diaria). Umbrales de aprobado en esa config, marcados PROVISIONAL (los deciden Carlos y Sebastián). Tests con series conocidas |
| C5 | `events/` miedo del mercado | `feat/events` | `events/fear.py`: VIX (símbolo `^VIX` con la fuente Yahoo de `data/`, `AssetClass.INDEX`) → `MarketEvent` categoría `miedo` con impacto y urgencia; `FearEventSource` cumple `EventSource`. Tests: VIX alto → evento, normal → nada |
| C6 | `validation/` avanzado | `feat/validation-avanzado` | `cpcv.py` (validación cruzada combinatoria con purga → probabilidad de sobreajuste), `trial_registry.py` (registro de TODAS las pruebas: nº de pruebas y varianza de Sharpe para el Sharpe deflactado), `robustness.py` (variar parámetros ±20 % y comprobar meseta; Monte Carlo remezclando operaciones para el rango de drawdown). Integrar en `ValidationReport`. Tests |

### Sebastián — riesgo, director, simulador y broker

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S1 | `risk/` motor de riesgo | `feat/risk` | `limits.py` (valida `config/risk_limits.example.yaml`), `costs.py` (`CostModel`: comisión + medio spread + slippage desde la sección `costs`; **única fuente de costes**, la usan portfolio y el simulador), `kill_switch.py` (`KillSwitch`), `risk_engine.py` (`RiskEngine` cumple `RiskGate`). Todas las reglas (tamaño, FLAT, SHORT, redondeo, REDUCE, kill-switch, claves de `checks`) están en el docstring de `RiskVerdict`: implementarlas tal cual. Tests de cada regla |
| S2 | `portfolio/` votación + Monte Carlo | `feat/portfolio` | `director.py` → `VotingDirector` cumple `Director` (recibe `BarReader` en el constructor). v1 sin ML, fórmulas fijas (parámetros en `config/portfolio.example.yaml`, créalo):<br>(1) voto = signo × strength × confidence; FLAT vota 0 **pero cuenta en el denominador** (6 de 10 a favor no es lo mismo que 1 de 1);<br>(2) estrategias del mismo grupo correlacionado se promedian y el grupo pesa como `n / (1 + (n−1)·ρ)`;<br>(3) puntuación = Σ peso·voto / Σ peso ∈ [−1, 1]; probabilidad de votación = 0,5 + 0,5·\|puntuación\|;<br>(4) `monte_carlo.py`: bootstrap con semilla fija de los retornos recientes del activo, horizonte según el `Horizon` de las señales (SHORT 5, MEDIUM 20, LONG 60 velas), con stop y costes → probabilidad de beneficio;<br>(5) probabilidad final = mínimo de (3) y (4); si < `min_probability` → `None`;<br>(6) `proposed_fraction` = `base_risk` × clip((p − `min_probability`) / (`full_probability` − `min_probability`), 0, 1);<br>(7) `stop_distance` = 2 × ATR(14) / precio, entre 0,5 % y 30 %;<br>(8) costes con un `CostEstimator` (en los tests, uno falso);<br>(9) con posición abierta: puntuación de signo contrario más allá de `exit_threshold` → FLAT; a favor → `None` (no se amplía);<br>(10) `events` se ignoran en v1. Ids: `trend_v1`, `mean_reversion_v1`, `momentum_v1`. Tests |
| S3 | `backtest_and_sim/` simulador | `feat/simulador` | `sim_broker.py` → `SimBroker(reader, costs)` cumple `Broker` tal como lo describe su docstring en `core/interfaces.py` (`submit` deja pendiente, `fills(now)` ejecuta en la apertura de la vela siguiente, `configure`, `state`); lleva cash, posiciones (con `last_price`), equity, pico y equity de inicio de día UTC. Tests: compra, cierre FLAT, costes, BLOCK no hace nada, nunca usa datos del futuro |
| S4 | `execution/` IBKR en paper | `feat/ibkr-paper` | `ibkr_broker.py` → `IbkrBroker` cumple `Broker` (mismo docstring) contra la cuenta **paper** de IBKR (TWS/Gateway, puerto 7497, datos en `.env`); reconcilia posiciones al arrancar. Tests con un cliente falso (sin conexión real) |

## Etapa 2 · Juntarlo todo (Sebastián) · Investigación (Carlos)

Cada uno empieza su Etapa 2 al acabar sus bloques de la Etapa 1. Sebastián integra lo que ya esté en `main`.

### Sebastián — integración

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S5 | `engine/` integración | `feat/integracion` | `engine/runner.py`: en cada paso de tiempo `now`: `broker.fills(now)` → `broker.configure(...)` con capital y `KillSwitch` → `broker.state(now)` → para cada activo: `PointInTimeReader(adjusted=True)` → estrategias → `Director` → `RiskGate` → `broker.submit` → `Journal` (mismo código con `SimBroker` e `IbkrBroker`). Acciones corporativas: la fuente en memoria de `data/` hasta que I2 proponga una real. `engine/journal.py`: diario en DuckDB/JSON. `engine/backtest.py`: `python -m engine.backtest --desde 2015-01-01` lanza un backtest completo y muestra el informe de `validation/`. Guarda el kill-switch entre reinicios. Test de punta a punta con datos sintéticos |
| S8 | `risk/` costes por bolsa | `feat/costes-por-bolsa` | Propuesta de I1 (`docs/investigacion/I1_costes_ibkr.md`): en la sección `costs`, sobrescritura opcional por `exchange` del instrumento (p. ej. `BME`, `XETRA`, `LSE`) con `commission_rate` + `commission_min` (Europa: 0,05 %, mínimo 3 €) y un nuevo `buy_tax_rate` que solo se cobra en compras (España 0,2 %, Francia 0,4 %, Italia 0,1 %, Reino Unido 0,5 %), y `commission_max_rate` (tope del 1 % de IBKR). Sigue siendo la única fuente de costes. Tests de cada caso |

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

## Etapa 2b · Bloques nuevos salidos de la investigación (I1–I5)

Cada fila dice de qué documento sale; **léelo antes de empezar** (`docs/investigacion/`). Mismo método que la
Etapa 1: en orden, uno a la vez, rama fija. Los marcados **DECISIÓN** necesitan antes que Carlos y Sebastián decidan
lo indicado (y si cambian `core/`, aprobarlo los dos). Los IDs y ramas de esta tabla sustituyen a los «ID sugerido» de
cada investigación.

### Carlos — validación, estrategias, eventos y datos

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| C7 | `validation/` rejilla ampliada | `feat/validation-rejilla` | De I3 §Propuesta: en `robustness.py`, pasos absolutos y "en espejo" (RSI 25/75 – 35/65), parámetros excluidos de la rejilla (`min_universe`, `full_universe`) y nº de operaciones de cada variante en el informe. Tests |
| C8 | `strategies/` v2 de las 3 ★ | `feat/estrategias-v2` | De I3: parámetros por clase de activo (cripto: momentum 21/0), histéresis en `momentum_v2` (no entrar/salir del grupo en cada vela), separación de medias normalizada por volatilidad en `trend_v2`. Los valores por defecto NO cambian hasta pasar validación. Tests |
| C9 | `strategies/tsmom.py` | `feat/estrategia-tsmom` | De I4 ficha 7: `TimeSeriesMomentumStrategy(params=None)`, id `tsmom_v1`, horizonte LONG; signos de 1, 3 y 12 meses, solo con el último cierre de mes. Tests con velas sintéticas |
| C10 | `events/earnings.py` calendario de resultados | `feat/events-resultados` | De I5 (y I4 ficha 8): fuente gratuita (Finnhub) → `MarketEvent` categoría `resultados` con fecha conocida PROVISIONAL 5 sesiones antes. Cumple `EventSource`. Tests con un cliente falso |
| C11 | `strategies/seasonality.py` | `feat/estrategia-estacionalidad` | De I4 ficha 11: id `seasonality_v1`, solo el efecto cambio de mes. Avisar en el PR del peso de los costes. Tests |
| C12 | `strategies/panic_rebound.py` | `feat/estrategia-panico` | De I4 ficha 9: `PanicReboundStrategy(reader, eligible, params=None)`, id `panic_rebound_v1`, pánico y rebote; lee `^VIX` con el `BarReader` (el instrumento puede importarse de `events/fear.py`, C5). Tests |
| C13 | `events/regime.py` filtro de régimen | `feat/events-regimen` | De I4 ficha 12: `EventSource` que entrega `MarketEvent` categoría `regimen` (risk-on / risk-off). No vota. Tests |
| C14 | `events/` put/call y miedo cripto | `feat/events-sentimiento` | De I5: `events/put_call.py` (Cboe, peso bajo, solo confirmación) y `events/crypto_fear.py` (alternative.me, con atribución). Tests |
| C15 | `events/` noticias en modo sombra | `feat/events-noticias` | De I5: grabar noticias gratis (IBKR) con `received_at`, clasificarlas con Claude Haiku guardando fecha, modelo y versión del prompt (nunca reclasificar el pasado), `NewsEventSource`. En sombra: se graban, no ajustan riesgo todavía. Tests con cliente falso (sin red) |
| C16 | `data/` universo point-in-time | `feat/data-universo` | De I2: identificador permanente de cada valor (los tickers se reutilizan) y universo según la fecha. Tests |
| C17 | `data/` deslistados | `feat/data-deslistados` | De I2: evento de deslistado con último precio; si falta, `delisting_return_default` por bolsa (Nasdaq −0,55; NYSE/AMEX −0,30 **PROVISIONAL, sin confirmar**); `survivorship_check`; lector de Binance para cripto. Avisar a Sebastián (S13). Tests |
| C18 | `data/` listado gratuito (Alpha Vantage) | `feat/data-listado-gratis` | Decisión #25 (datos gratis): `LISTING_STATUS` de Alpha Vantage → CSV de universo de C16, en vez de Sharadar. Tests |
| C19 | `data/` bolsas europeas | `feat/data-bolsas-europa` | De S8: sesión de cierre de SBF y BVME y alias de códigos de IBKR (p. ej. IBIS = XETRA). Tests |
| C20 | `strategies/breakout.py` | `feat/estrategia-ruptura` | De I4 fichas 4 y 5: id `breakout_v1` (ruptura de rango con volumen) con la compresión de volatilidad como modo. Tests |
| C21 | `strategies/earnings.py` | `feat/estrategia-resultados` | De I4 ficha 8: id `earnings_v1` (usa C10). Tests |
| C22 | `strategies/pairs.py` | `feat/estrategia-pares` | De I4 ficha 6. **DECISIÓN / BLOQUEADO:** necesita cortos (`allow_short`) y aprobar las dos patas a la vez (cambio en `core/`) |

### Sebastián — director, riesgo y motor

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S9 | `portfolio/` director v2 | `feat/director-v2` | De I3 §7 e I4: (1) **salida por tiempo** según el `Horizon` de la entrada; (2) **DECISIÓN:** un FLAT con `confidence` 0 cuenta como abstención (cambia la regla (1) de S2 y el docstring de `Signal` en `core/`); (3) leer eventos `regimen` de C13; (4) `correlation_groups` nuevos de I4. Tests |
| S10 | `risk/` volatilidad objetivo de la cartera | `feat/vol-objetivo` | De I4 ficha 10: limitar el riesgo total de la cartera a una volatilidad objetivo (no es una estrategia que vote). Determinista. Tests |
| S11 | `portfolio/event_overlay.py` | `feat/portfolio-eventos` | De I5 reglas R1–R6: multiplicador de riesgo 0..1 solo para entradas nuevas (mínimo de todos, nunca > 1); los eventos de todo el mercado no deben frenar cripto salvo que se indique. Determinista. Tests |
| S12 | `risk/` costes por bolsa y clase | `feat/costes-bolsa-clase` | De S8 (opcional: solo si Sebastián lo pide; si no, saltarlo): sobrescritura por bolsa **y** clase de activo para no cobrar impuestos de compra a los ETF europeos. Tests |
| S13 | `engine/` deslistados | `feat/motor-deslistados` | De I2/C17: el motor consume el evento de deslistado y cierra la posición al último precio (o con el retorno por defecto). Test de punta a punta |
| S14 | `risk/` + `engine/` kill-switch cierra todo | `feat/kill-switch-cierra` | Decisión #28: al saltar, además de bloquear entradas, cierra todas las posiciones (órdenes de cierre que pasan por el broker con el mismo código en simulación y real). Si salta por estado inválido (NaN, datos corruptos) bloquea y avisa, pero NO cierra. Tests de los dos casos |
| S15 | `execution/` + `portfolio/` stop en el broker, fijo o trailing | `feat/stop-broker` | Decisión #29: el stop se coloca como orden en IBKR (y el simulador lo imita) además de comprobarlo el motor; el director elige por operación entre fijo y trailing de forma determinista y lo registra en el diario; parámetros en config para que la validación compare ambos. Tests |
| S16 | `risk/` tamaño con costes | `feat/tamano-con-costes` | Decisión #30: la cantidad se calcula para que pérdida al stop + comisión + spread + slippage (`CostEstimator`) no supere el riesgo marcado. Tests |
| S17 | `execution/` + `engine/` splits en real | `feat/splits-real` | Decisión #31: antes de operar en IBKR se leen los splits/dividendos del día (C3), se ajustan stops y cantidades y se cuadran con las posiciones de IBKR; si no cuadra, ese activo no opera ese día y se avisa. Tests con broker falso |
| S18 | `engine/` vela del viernes | `feat/vela-tardia-calendario` | Decisión #32: una vela solo se descarta por "tardía" si la siguiente sesión ya abrió (calendario de sesiones de `data/sessions.py`, festivos fuera de alcance); la del viernes vale hasta la apertura del lunes. Tests |

## Etapa 2c · Operar en paper, ML y laboratorio (Sebastián)

Huecos encontrados al revisar `main` el 7 de diciembre: sin ellos el motor solo sabe hacer backtest. Mismo método
(en orden, uno a la vez, rama fija). Ninguno decide las cuestiones abiertas (cortos, capital y pérdida máxima,
umbrales, nube, Kraken): todo lo que dependa de ellas queda **configurable** con el valor prudente de hoy. Los
puertos de dinero real siguen bloqueados en `execution/settings.py` y ningún bloque los abre.

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S19 | `engine/` operar en paper cada sesión | `feat/operar-paper` | `engine/live.py`: `python -m engine.live` ejecuta el mismo `Engine.step(now)` con `IbkrBroker` (solo paper: las guardas de `execution/settings.py` no se tocan). En bucle (`--bucle`) da un paso cada pocos minutos mientras el mercado de algún activo esté abierto (cripto 24/7; bolsa según el horario de `config/data`), o uno solo con `--una-vez`. Decide sobre cada activo cuando tiene vela nueva. Antes de cada paso actualiza las velas con `data/` y comprueba que la última vela es la de la sesión; si no, no opera ese activo y lo apunta. Diario JSONL, estado y kill-switch persistentes en disco (los de S5); candado para que no corran dos procesos; capital asignado, universo y hora en `config/live.example.yaml`. Tests de punta a punta con cliente IBKR falso (sin red) |
| S15b | `execution/` probar los stops en IBKR paper | `feat/stop-broker-paper` | `python -m tools.probar_stops_ibkr`: contra la cuenta **paper** (TWS/Gateway abierto en el PC de Sebastián) coloca y cancela una orden `TRAIL` y una `STP LMT` de 1 acción y comprueba que IBKR las acepta con los campos que manda `IbkrBroker` (S15). Guarda el resultado en `docs/pruebas/S15b_<fecha>.md`. Lo ejecuta un humano: la sesión de Claude no tiene red. Tests del script con cliente falso |
| S20 | `portfolio/` director con ML | `feat/director-ml` | Requisito 5 de ARQUITECTURA: modelo reproducible (semilla fija) que pondera los votos de cada estrategia según su historial y el régimen, aprendiendo del diario con resultados **netos de costes**. Solo reentrena en cada ciclo de walk-forward y con un mínimo de operaciones (config); cada versión del modelo queda guardada y registrada en `trial_registry` y solo sustituye a la anterior si pasa `validation/`. Mientras no haya modelo aprobado, el director sigue siendo `VotingDirector` (S2/S9). Cumple `Director`. Tests sin mirar al futuro |
| S21 | `engine_ai/` laboratorio con Claude | `feat/engine-ai` | Claude por API (clave en `.env`, modelo y límite de gasto en `config/engine_ai.example.yaml`): lee el diario y las métricas, propone variantes de parámetros y explica decisiones en lenguaje claro. Sus propuestas van a `validation/` y al registro de pruebas; **nunca** envía órdenes ni toca el riesgo. Si la API falla, el motor sigue igual y se apunta. Tests con cliente falso (sin red) |

**Propuesta para Carlos (no es bloque hasta que él diga que sí):** **C23** `data/` velas intradía de bolsa
(rama `feat/data-intradia`): fuente de velas de 1 h para acciones y ETF (p. ej. históricos de IBKR) para que el
motor pueda decidir durante la sesión y no solo al cierre (lo pidió Sebastián el 7 dic). Antes de operar con ellas,
validar las estrategias en ese marco temporal. La cripto ya puede usar 1 h con `ccxt:<exchange>:1h`.

Después de S21 siguen **S6** y **S7** (Etapa 3), que pasan a ser lo siguiente de Sebastián cuando el motor esté
operando en paper.

## Etapa 3 · Interfaz (al final de todo)

Primero queremos el producto funcionando para nosotros (decisión #24 de `docs/DECISIONES.md`): la API y la app
se hacen cuando el motor esté validado y operando en paper. Hasta entonces nadie empieza S6 ni S7.
**Cambio del 7 dic (Sebastián):** se adelantan S6 y S7 a antes del paper; S7 se diseña con la descripción que dé Sebastián. Carlos: si no estás de acuerdo, dilo en el PR de S6.

### Sebastián — interfaz

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| S6 | `product_api/` API local | `feat/api` | FastAPI: estado de la cuenta, posiciones, diario, estrategias, lanzar backtest, capital asignado, modo (simulación / semiautomático / automático) y kill-switch. Tests con el cliente de pruebas de FastAPI |
| S7 | `app/` escritorio | `feat/app` | Tauri + React con las pantallas de ARQUITECTURA (primero Panel principal, Diario y Ajustes con kill-switch) y notificaciones nativas, conectada a `product_api/` |
| S7b | `app/` + `product_api/` estadísticas y chat | `feat/app-estadisticas-chat` | Pedido por Sebastián el 7 dic. `GET /estadisticas`: % de aciertos, ganancias y pérdidas, profit factor, esperanza, rachas, drawdown, Sharpe; por estrategia (acierto de su voto), activo, mes y sentido; netas de costes y con las reglas de `validation/metrics.py`. `GET/POST /chat`: preguntas libres al agente (Claude de `engine_ai`, con su límite de gasto) con los datos del motor; solo explica, nunca opera. Pantallas "Estadísticas" y "Preguntar al agente" en la app. Tests con cliente de Claude falso |
| S7d | `app/` + `product_api/` seguimiento del aprendizaje | `feat/app-aprendizaje` | Pedido por Carlos el 7 dic. Pantalla **"Aprendizaje"** que muestra cómo aprende el bot, solo leyendo lo que ya guarda el motor (`ml_model.json` de S20, `trial_registry.jsonl`, propuestas de `engine_ai` de S21 y el diario). (1) **Versiones del modelo:** línea de tiempo con fecha, nº de operaciones usadas, fin de los datos, aprobada o rechazada, pérdida logarítmica fuera de muestra frente a la referencia y la nota; cuál está en uso. (2) **Pesos por estrategia:** gráfico de cómo cambia el peso de cada estrategia entre versiones y tabla de la versión en uso (1 = sin cambio). (3) **Próximo reentreno:** fecha según `retrain_every_days` y cuántas operaciones cerradas faltan para `min_trades`; si no hay modelo aprobado, decirlo claro ("el director vota sin ML"). (4) **Acierto de cada estrategia en el tiempo:** acierto de su voto por mes, neto de costes, para ver si mejora o se degrada. (5) **Registro de pruebas:** nº total de pruebas, Sharpe deflactado y aviso de sobreajuste cuando crecen las pruebas sin mejorar. (6) **Propuestas del laboratorio:** cada propuesta de Claude con su motivo, estado (pendiente, validada, rechazada) y resultado de `validation/`. Rutas `GET /aprendizaje`, `/aprendizaje/modelos`, `/aprendizaje/pruebas`, `/aprendizaje/propuestas`. Solo lectura: la pantalla no reentrena, no aprueba modelos ni cambia parámetros. Con modo demostración. Tests con archivos falsos |
| S7e | `app/` + `product_api/` más funcional | `feat/app-funcional` | Pedido por Carlos el 7 dic. (1) **Salud del sistema** (en el Panel): motor vivo o parado, último paso, última vela de cada activo y si va atrasada, conexión con IBKR paper, candado de proceso y kill-switch con su motivo. (2) **Alertas configurables** (notificación nativa): caída desde el máximo por encima de un % elegido, precio cerca del stop, vela atrasada, decisión bloqueada por riesgo, motor sin dar pasos en X minutos. Se guardan en los ajustes de la app; no cambian nada del motor. (3) **Exportar a CSV** el diario, las operaciones cerradas y las estadísticas. (4) **Validación desde la app:** lanzar `tools.validar_todo` como trabajo en segundo plano con progreso y ver el informe al terminar (si no hay internet, decirlo). (5) **Comparar backtests:** dos o más guardados lado a lado (curvas superpuestas y métricas en tabla). (6) **Detalle de una decisión:** al pulsar una línea del diario, ver votos de cada estrategia, pesos, probabilidad del director frente a Monte Carlo, veredicto de riesgo con sus `checks` y la ejecución con sus costes. (7) **Búsqueda y filtros** en el diario por fechas, estrategia y resultado. (8) **Informe semanal:** resumen automático (resultado neto, mejores y peores operaciones, qué aprendió el modelo) con opción de que el agente lo explique, respetando su límite de gasto. Nada de esto envía órdenes ni toca `risk/`. Los modos semiautomático y automático quedan fuera hasta que se decida cómo funcionan. Tests |
| S7c | `app/` + `product_api/` + `engine_ai/` + paquete | `feat/graficos-y-paquete` | Pedido por Sebastián el 7 dic. Gráficos de velas estilo TradingView (lightweight-charts) con entradas, salidas, stops, decisiones e indicadores de cada estrategia (`GET /activos`, `/velas`); Monte Carlo de la cuenta y de un activo (`/montecarlo`, `/montecarlo/activo`); backtests guardados e informes de validación (`/backtests/guardados`, `/informes`); modelo local compatible con OpenAI (Ollama…) además de Claude (`AI_PROVIDER` en `.env`); la API sirve la app; paquete descargable: `EMPEZAR_AQUI.md`, `Instalar`/`Arrancar` (.command/.bat/.sh), `tools/instalar.py`, `tools/arrancar.py` y Release «ultima» con `ai-trader.zip` |

## Decisiones que solo podéis tomar vosotros (bloquean valores, no código)

- **Capital orientativo y pérdida máxima aceptable** → hoy valores provisionales en `config/risk_limits.example.yaml`.
- **¿Se permiten cortos?** Hoy `allow_short: false` (las estrategias pueden votar SHORT, pero `risk/` no abre cortos).
- ¿Kraken para más cripto? Proveedor de nube para la fase final.

## Notas

- Las fases de `docs/ARQUITECTURA.md` son la hoja de ruta del producto; el orden de trabajo es el de este archivo.
- La rama `claude/project-thread-qrjchg` (otra versión de `data/` con pandas) **no se usa**; solo referencia para C3/I2.
- Lo que no está en esta tabla no se hace sin que Carlos o Sebastián lo pidan.

## Estado a 7 de diciembre (lo lee el Claude de cada uno al empezar)

> Esta sección resume el estado; lo que manda sigue siendo `docs/hechos/<ID>.md` en `main`.

- **Etapa 1 completa en `main`:** C1–C6 (Carlos) y S1–S5 (Sebastián). Entró con el PR #25 (integración de los
  PR #15–#24) más los arreglos de la auditoría #26–#29 y #38–#40, #42. `main`: 974 tests, ruff y mypy en verde.
- **Investigación en `main`:** I1–I5, S8 (costes por bolsa), la Etapa 2b (#37) y el orden de S6/S7 (#30).
  Los PR #31, #32, #37 y #41 se fusionaron tras resolver sus conflictos con la auditoría:
  - Costes: `commission_max_rate` **0 o ausente = sin tope** (se quedó el criterio de #25; S8 usaba `None`).
    `CostEstimator.estimate` recibe la cantidad **con signo** (+ compra, − venta: solo cambia el impuesto de compra).
  - Motor (#41 sobre #42): para las ejecuciones parciales se quedó la versión de #41, que además cubre reinicios.
  - `main`: 1019 tests, ruff y mypy en verde.
- **No queda ningún PR pendiente** (el #4 es la versión antigua de `data/` con pandas, que no se usa).
- **Carlos, tu siguiente paso:** la Etapa 1 y la investigación I1–I5 están hechas. Te quedan los **16 bloques de la
  Etapa 2b, C7–C22**, en orden (empieza por C7). C18 (comprar Sharadar) y C22 (pares, necesita cortos) esperan
  una DECISIÓN vuestra.
- **Sebastián, lo que te queda** (en este orden; detalle en las tablas de arriba):
  1. **S9** director v2: salida por tiempo, régimen (C13) y grupos de correlación. Su punto (2), la abstención de
     los FLAT, espera una DECISIÓN (cambia `core/`).
  2. **S10** volatilidad objetivo de la cartera (`risk/`).
  3. **S11** ajuste de riesgo por eventos (`portfolio/event_overlay.py`).
  4. **S12** costes por bolsa y clase: **opcional**, solo si Sebastián lo pide; si no, se salta.
  5. **S13** deslistados en el motor (necesita C17 de Carlos en `main`; mientras, objeto falso en los tests).
  6. **Etapa 3, al final de todo:** S6 (API local) y S7 (app), cuando el motor esté validado y operando en paper.

### Para Carlos (revisa tú, ya están en `main`)

Los PR #38 (datos, estrategias, eventos) y #40 (validation) pedían tu aprobación y se fusionaron con la de
Sebastián. Si algo no te convence, abre un PR que lo cambie. Puntos que dejaron sin tocar para que decidas:

- **Momentum mezcla velas horarias de cripto con diarias de bolsa:** `lookback`/`skip` cuentan velas, no tiempo.
- **Momentum con un activo de datos viejos** (ingesta parada, deslistado): sus últimas velas cubren otro
  periodo y se comparan igual. Va con lo anterior: medir en tiempo, o descartar activos con el último cierre
  demasiado antiguo.
- **Velas con volumen 0 se ejecutan en el simulador** (no hubo negociación real).
- **VIX: la histéresis se limita a `lookback_bars` (260):** si el VIX pasa más de un año entre 22 y 25 tras un
  episodio, el episodio se pierde. Muy improbable.
- **Validation (#40):** el Monte Carlo de drawdowns mide solo al cierre de cada operación y sobre capital fijo
  (puede salir menor que el real); con parámetros enteros pequeños el ±20 % se sale del rango; `cpcv_check` no
  comprueba que N y k coincidan con la config.

### Decisiones abiertas de Carlos y Sebastián (no las decide ningún Claude)

Todas juntas, para tenerlas a mano. Cuando decidáis una, apuntadla en `docs/DECISIONES.md` y quitadla de aquí.

**Bloquean un bloque:**
- **Abstención de los FLAT (S9):** ¿un FLAT con `confidence` 0 deja de contar en el denominador del director?
  Cambia `core/` (aprobarlo los dos).
- **Comprar Sharadar, 299 $/año (C18):** antes de validar sobre acciones sueltas (datos sin sesgo de supervivencia).
- **¿Se permiten cortos? (C22, pares):** hoy `allow_short: false`; los pares además necesitan aprobar las dos patas
  a la vez (cambio en `core/`).

**Del motor y el riesgo (hoy funciona de forma prudente, pero hay que elegir):**
- **Kill-switch:** ¿solo bloquea entradas o también cierra las posiciones abiertas? ¿Un estado no válido (equity
  NaN) lo activa? Hoy solo bloquea entradas.
- **Tipo de stop:** fijo, trailing u orden de stop colocada en el broker (hoy el motor lo comprueba al cierre).
- **¿El tamaño de posición descuenta los costes?** (y el director aún no tiene en cuenta los topes de exposición
  y efectivo de `risk/` al estimar costes).
- **Splits y dividendos en IBKR:** cómo tratarlos en real (en simulación ya se aplican, C3). Relacionado: con
  `step` > 1 un split pasa a efectivo lo que no llega al paso; y el stop de un corto con un split publicado tarde.
- **Vela del viernes en paper/real (#42):** el filtro de "vela publicada demasiado tarde" (`engine/runner.py`)
  descarta la vela del viernes si el paso corre el sábado o el lunes antes de la apertura. Opciones: medir el
  retraso de publicación, o filtrar solo si la siguiente apertura ya pasó (necesita calendario de sesiones).

**De producto (bloquean valores, no código):** capital orientativo y pérdida máxima (hoy provisionales en
`config/risk_limits.example.yaml`), Kraken sí/no, proveedor de nube y los umbrales de aprobado de `validation/`
(marcados PROVISIONAL).
