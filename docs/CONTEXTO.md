# Contexto completo del proyecto (memoria compartida)

> Resumen de todo lo hablado entre Carlos y su Claude hasta el 4 de diciembre de 2026, para que **el Claude del
> colega arranque sabiendo exactamente lo mismo**. Es memoria de equipo: si algo cambia, se añade aquí (sección
> "Cambios posteriores") y en `docs/DECISIONES.md`. Léelo entero en tu primera sesión.

## 1. Quiénes somos y cómo trabajamos

- **Carlos**: impulsor del proyecto. Principiante con Claude y con Git; trabaja en Windows con PowerShell. Habla en español.
- **El colega**: socio del proyecto. Los dos tienen Claude Pro.
- **Cómo quiere Carlos que se trabaje** (vale también para el colega salvo que diga otra cosa):
  - Fases pequeñas, limpias y ejecutables; nada de programar el sistema entero de golpe.
  - Explicar brevemente el *porqué* de cada decisión técnica, sin humo ni promesas de rentabilidad.
  - Señalar siempre sesgos estadísticos, fallos de ejecución y riesgos operativos antes de dar algo por bueno.
  - Código tipado, modular, documentado y fácil de probar.
  - Respuestas directas, en español, con pasos concretos (es principiante: si hay que hacer algo en GitHub o en
    la terminal, dar el paso exacto o hacerlo por él).
  - Antes de decisiones importantes le gusta que se investigue a fondo (p. ej. pidió investigar el mejor lenguaje
    antes de escribir código).

## 2. La idea, con palabras de Carlos

> "Quiero crear un sistema de operaciones de trading que funcione como un software apalancado en la IA. Que la IA
> analice datos y estudios constantemente, que use 10 estrategias o más para operar y las mezcle con una especie de
> simulación de Monte Carlo, que detecte noticias relevantes que muevan el mercado, incluido su miedo, y se aproveche
> de eso; que sea un software que se pueda descargar y que quien lo descargue ya lo tenga funcionando, que mande
> notificaciones y haga operaciones por sí solo. Antes de eso quiero hacer pruebas en un entorno de prueba."

## 3. Cómo evolucionó (y por qué)

1. **Lenguaje → Python** (+ SQL/DuckDB para datos). Investigado a fondo: el lenguaje solo importa si compites en
   microsegundos, y con un broker minorista no se compite ahí. Python es el estándar quant y donde la IA programa
   más fiable. C++/Rust descartados (NautilusTrader ya trae núcleo en Rust controlado desde Python).
2. **Vía → híbrida.** Ni todo desde cero (los bugs del motor de backtest inventan beneficios) ni plataforma cerrada
   tipo QuantConnect (ata la lógica a su plataforma). Programamos lo que es ventaja propia (riesgo, eventos, IA,
   validación) y usamos motores probados: **vectorbt** para explorar y **NautilusTrader** para simular y operar con el
   mismo código.
3. **Lecciones de la investigación que mandan sobre todo lo demás:**
   - El **sobreajuste** es el enemigo nº 1 → Sharpe deflactado, CPCV, walk-forward con purga, registro de todas las pruebas.
   - **La IA investiga, no opera sola**: los agentes LLM pierden gran parte de su rendimiento fuera de su periodo de
     entrenamiento. Por eso Claude propone y la validación decide.
   - **Evitar el intradía**: horizontes de horas, días y semanas.
   - Empezar con **3 estrategias**, no 10, y validar antes de ampliar.
4. **Notificaciones → app de escritorio, nada de Telegram.** Carlos rechazó Telegram por "cutre". Será una app
   nativa Mac + Windows con **Tauri + React**, notificaciones del sistema e interfaz profesional. Es la **última fase**.
   Electron (pesado) y Qt (menos pulido) descartados. Para distribuirla hay que firmarla (Apple Developer / certificado Windows).
5. **"Software en un pendrive" → instalador + motor siempre encendido.** Un sistema que opera solo no puede depender
   de un portátil que se suspende. Por eso el motor acabará **en la nube 24/7** y la app se conecta a él.
6. **Documento de arquitectura** (`docs/ARQUITECTURA.md`): Carlos pidió primero la estructura completa antes de
   programar. Ese documento es la referencia oficial.
7. **Requisitos confirmados por el equipo** (mandan sobre todo): backtest point-in-time, backtest y tiempo real a la
   vez, votación de estrategias (6 de 10 a favor sube la probabilidad), probabilidad contrastada con Monte Carlo y
   luego filtro de riesgo, ML que aprende con costes reales, walk-forward obligatorio, todos los mercados, nube con
   Claude, capital ajustable desde las pruebas e Interactive Brokers.
8. **Matices que Claude aplicó a esos requisitos** (aceptados):
   - "La IA que decide cada operación" es **machine learning** (rápido, gratis, reproducible), no Claude. Claude lee
     noticias, mide el miedo (Haiku), investiga en el laboratorio (Sonnet/Opus) y explica las decisiones.
   - **6 contra 4 no siempre es mayoría**: estrategias correlacionadas cuentan casi como un voto; el ML lo corrige.
   - El ML **solo reentrena en cada ciclo de walk-forward**, con mínimo de operaciones, para no aprender ruido.
   - "Tiempo real durante el entrenamiento" = paper trading en IBKR + opcionalmente una cantidad pequeña de dinero real.
   - Los índices se operan vía ETF, futuros o CFD.
9. **Motor de IA**: se empezó pensando en **Ollama en local** (gratis para desarrollo); después se decidió que el
   sistema final corre **en la nube con Claude por API** (unos 15–25 $/mes aparte de Pro, con límite de gasto).
10. **Broker → IBKR**: cubre acciones, ETF, índices, futuros, forex y 11 criptos (vía IB Ireland) con cuenta paper, y
    NautilusTrader tiene adaptador. Hueco: pocas criptos → **Kraken** opcional (pendiente). Saxo descartado. Alpaca
    fue la alternativa inicial.
11. **Legal**: para uso propio no hay problema. Ofrecerlo a terceros en España puede requerir autorización (CNMV/MiFID).
    Consulta con abogado antes de distribuir. Se diseña para dejar ambas opciones abiertas.
12. **Trabajo en equipo (4 de diciembre)**: Projects de Claude no se puede compartir entre cuentas Pro (solo Team/Enterprise),
    así que **la memoria común vive en este repo**. Repo privado `aitarder/ai-trader`, conectado a Claude.
    Trabajo por ramas + PR con revisión cruzada. Reparto por módulos (hoy en `docs/TAREAS.md`), primero con Carlos en
    riesgo y luego **intercambiado: Carlos = datos/estrategias/eventos/IA/app, colega = riesgo/validación/portfolio/simulación/ejecución/API**.

> **Ojo:** las secciones 3 a 5 cuentan la historia. El reparto y el plan vigentes están SOLO en `docs/TAREAS.md`.

## 4. Lo que está decidido / pendiente

Decidido: ver `docs/DECISIONES.md` (fuente oficial).

Pendiente (preguntar al equipo antes de asumir nada):
- **Capital orientativo y pérdida máxima aceptable** → bloquea los límites definitivos de `risk/`.
- Proveedor de nube para el despliegue final.
- ¿Añadir Kraken para más criptos?
- Fuente de datos históricos para la Fase 1 (propuesta: gratuitas para empezar —yfinance/Stooq, CCXT para cripto— y IBKR después).

## 5. Estado del código (4 de diciembre)

- Estructura de carpetas creada, `core/contracts.py` (tipos comunes point-in-time) y `strategies/base_strategy.py`
  (plantilla que da error si una estrategia ve el futuro), con 9 tests y CI (ruff + mypy + pytest).
- Aún **no existe** `risk/risk_engine.py`: es la primera tarea del colega.

## Cambios posteriores

- **2026-12-04 (tarde):** el repo se movió a la organización `aitarder/ai-trader` (Claude no dejaba a Sebastián
  conectarse a un repo de cuenta personal). Los dos Claude hicieron `data/` por duplicado y dedicaban demasiado
  tiempo al protocolo, así que se simplificó todo: **un único plan en `docs/TAREAS.md`**, una rama fija por bloque y
  nada de bitácora ni comandos obligatorios. **Nuevo reparto (DECISIONES #18):** el motor a medias (Carlos: data,
  strategies, validation, events; Sebastián: risk, portfolio, backtest_and_sim, execution); luego Sebastián integra
  y hace la interfaz y Carlos investiga. Sebastián se llama Sebastián (usuario GitHub sebastianciobota75-glitch).
- **2026-12-07 (noche):** Sebastián quiere que el motor opere en paper con el Mac apagado. Se prepara `servidor/`
  (PR 90): IB Gateway + IBC + motor en Docker para un servidor Linux (Hetzner de pago u Oracle Always Free gratis),
  con instalador, orden `bot` y guía. Oracle le rechazó el registro, así que se añade la guía para un ordenador viejo
  de casa con Ubuntu Server. Las 1000 NVDA previas de la paper se **ignoran** (`IBKR_IGNORAR=NVDA`, PR 89), no se
  adoptan.
- **2026-12-08:** el ordenador de casa es una **Surface Pro 7** (i5-1035G4, 8 GB, Windows 11 Home) y Sebastián no
  quiere borrarla. Se hace la variante Windows (PR 101, `servidor/GUIA_WINDOWS.md`): Python 3.12 (con el *Python
  Install Manager*: `py install 3.12`), IB Gateway Stable + IBC, tareas «AI Trader - IB Gateway» y «AI Trader -
  Motor» al iniciar sesión, sin reposo enchufada. Montada y comprobada tras reiniciar; el bot del Mac se paró. Al
  arrancar, IB Gateway tardaba más de 10 s en sincronizar → `connect_timeout_s` a 30 s (PR 102). Tras reiniciar, la
  wifi no conectaba sola (perfiles en «manual», puestos en automático) y se abría un navegador (OneStart, adware
  instalado en 2025, desinstalado). Detalle en `docs/pruebas/2026-12-08_surface.md`.
