# `app/` · AI Trader para Mac y Windows

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S7 (ver `docs/TAREAS.md`)

Panel de control del motor: ver la cuenta, las posiciones, el diario de decisiones, las estrategias y los backtests,
y parar todo con un botón. La app **nunca habla con el broker ni guarda claves**: lee la API local del motor
(`product_api/`) y le deja órdenes de control (kill-switch, capital, modo, backtests). Si la cierras, el motor sigue.

| Sección | Qué tiene |
| --- | --- |
| Panel | Valor de la cuenta, resultado de hoy, capital asignado, efectivo, caída desde el máximo, curva de equity y de drawdown (con tabla), actividad reciente y **Salud del sistema** (motor vivo o parado, último paso, última vela de cada activo y si va atrasada, IBKR paper, candado de proceso y kill-switch con su motivo) |
| Posiciones | Cada posición con precio medio, último, resultado, stop y distancia al stop; órdenes para la próxima vela |
| Estadísticas | % de aciertos, resultado neto, profit factor, esperanza, ganancia y pérdida media, mejor y peor operación, rachas, duración, costes; rentabilidad, caída máxima, Sharpe y Sortino; decisiones aprobadas/reducidas/bloqueadas; resultado por mes; por estrategia (acierto de su voto), por activo y por sentido; lista de operaciones cerradas. Todo neto de costes y filtrable por periodo. **Informe semanal** automático (resultado neto, mejores y peores operaciones, qué aprendió el modelo) con opción de que el agente lo explique (con su límite de gasto). Exportar operaciones y estadísticas a CSV |
| Diario | Decisiones (con los votos de cada estrategia, probabilidad, tamaño, costes y límites de riesgo), ejecuciones y avisos; filtros por tipo, activo, fechas, estrategia, veredicto de riesgo y resultado de la operación; exportar a CSV; al abrir una decisión: pesos del modelo, probabilidad del director frente a Monte Carlo, cada límite de riesgo y la ejecución con sus costes |
| Gráficos | Velas al estilo TradingView (lightweight-charts) de cada activo, del motor o de un backtest guardado: entradas y salidas, stop inicial de cada operación y stop actual, decisiones reducidas o bloqueadas, medias, Donchian, Bollinger y RSI con los parámetros de cada estrategia, volumen; al pasar el ratón, la decisión de esa vela con los votos |
| Monte Carlo | De la cuenta: abanico de las próximas 50/100/250 operaciones remezclando las reales, probabilidad de perder, reparto del capital final y caída máxima con otros órdenes contra el límite de riesgo. De un activo: el contraste del director (probabilidad a favor, de tocar el stop y resultado medio) con horizonte, stop y sentido a elegir |
| Estrategias | Peso del voto de cada estrategia según el ML (S20) y sus parámetros (solo lectura) |
| Backtests | Lanzar uno (periodo, activos, capital) y leer el informe; backtests guardados con su curva y números; informes de validación (walk-forward, CPCV, robustez); **comparar** 2 a 6 backtests guardados (curvas superpuestas y métricas en tabla); **validar desde la app** (lanza `tools.validar_todo` en segundo plano con progreso; avisa si no hay internet) |
| Aprendizaje | Cómo aprende el bot, solo lectura: versiones del modelo (fecha, operaciones, aprobada o rechazada, pérdida frente a la referencia), pesos por estrategia y su evolución, próximo reentreno y operaciones que faltan (o "el director vota sin ML"), acierto mensual del voto de cada estrategia, registro de pruebas con Sharpe deflactado y aviso de sobreajuste, y propuestas del laboratorio con su estado |
| Backtests | Lanzar uno (periodo, activos, capital) y leer el informe; backtests guardados con su curva y números; informes de validación (walk-forward, CPCV, robustez) |
| Preguntar al agente | Chat para preguntarle cualquier cosa sobre la cuenta, las operaciones, el diario o las estrategias. Contesta Claude (con el límite de gasto mensual de `config/engine_ai`) o un modelo local (Ollama u otro compatible con OpenAI), elegido en `.env`, con los datos del motor; solo explica, nunca opera |
| Ajustes | Conexión y token, capital asignado, modo de operación, notificaciones y **alertas configurables** (caída desde el máximo, precio cerca del stop, vela atrasada, decisión bloqueada por riesgo, motor sin dar pasos; solo avisan), claro/oscuro, modo demostración |

Siempre visibles: el modo (Simulación · paper) y **Parar todo** (kill-switch, pide un motivo). Si el kill-switch está
activo aparece una franja roja con **Reanudar** (pide quién). Atajos: ⌘/Ctrl + 1…9 y 0 para cambiar de sección.

## Instalar en Windows con un clic

El instalador de Windows **lleva todo dentro** (la app, la API y el motor): no hace falta Python, ni carpetas, ni
comandos.

1. Descarga **`AI.Trader_…_x64-setup.exe`** del último borrador de *Releases* (o, para probar una versión nueva, del
   run de *Actions → Instaladores de la app* → apartado *Artifacts* → `AI-Trader-Windows-instalador`).
2. Doble clic. No pide permisos de administrador. Si sale "Windows protegió su PC": **Más información → Ejecutar de
   todas formas**.
3. Ábrelo desde el **menú Inicio → AI Trader**. La app arranca por detrás su servidor local (127.0.0.1:8765), espera
   a que responda y se muestra. Al cerrar la app se cierra también el servidor.
4. Tus datos viven en **`%APPDATA%\AI Trader`** (pégalo en la barra del Explorador): `.env` (tus claves), `config/`
   (copias de los `*.example.yaml`; crea ahí `<nombre>.yaml` para cambiar algo), `data_store`, `engine_state`
   (diario y `motor.log`), `runs` y `reports`. Desinstalar la app no los borra.
5. Para que opere en paper: abre TWS o IB Gateway en paper **antes** de abrir la app (el motor solo arranca si
   responde, como con `Arrancar`).

Notas: si ya tienes `Arrancar.bat` en marcha, la app usa esa API y no arranca otra. Si usas un servidor remoto en
Ajustes y no quieres nada local, define la variable de entorno `AI_TRADER_SIN_SERVIDOR_LOCAL=1`. El instalador de
Mac sigue siendo solo la app (el motor se instala aparte con `Instalar.command`).

## Instalarla (para cualquier colega)

1. Descarga el instalador del último borrador de **Releases** del repositorio
   (o pide a Sebastián que lo genere: pestaña **Actions → Instaladores de la app → Run workflow**, tarda ~15 min).
   - **Mac:** `AI Trader_…_universal.dmg` → ábrelo y arrastra AI Trader a Aplicaciones.
   - **Windows:** `AI Trader_…_x64-setup.exe` → doble clic (no pide permisos de administrador).
2. Ábrela. La primera vez:
   - **Mac:** como no está firmada con un certificado de Apple, macOS avisa. Ve a **Ajustes del Sistema →
     Privacidad y seguridad → "Abrir igualmente"** (solo la primera vez).
   - **Windows:** si sale "Windows protegió su PC", pulsa **Más información → Ejecutar de todas formas**.
3. Sin motor en ese ordenador verás la bienvenida: pulsa **Ver la demostración** para recorrerla con datos
   ficticios (lo dice una franja amarilla en todas las pantallas).

## Conectarla con el motor

En el ordenador donde está el motor (carpeta del proyecto, con el `.venv` activado):

```bash
pip install -e ".[api,ai]"    # solo la primera vez (ai = chat con el agente)
python -m product_api          # deja la API escuchando en http://127.0.0.1:8765
python -m engine.live --bucle  # el motor (en otra terminal)
```

Para el chat, pon también `ANTHROPIC_API_KEY=...` en el `.env` del motor (el gasto mensual máximo está en
`config/engine_ai.example.yaml`; la app lo enseña). La app se conecta sola en unos segundos (el punto verde de abajo a la izquierda lo confirma). Si pusiste
`API_TOKEN=...` en el `.env` del motor, copia ese mismo valor en **Ajustes → Conexión**. La API solo escucha en
`127.0.0.1`: la app tiene que estar en el mismo ordenador que el motor (cuando el motor vaya a la nube, se cambia la
dirección en Ajustes y ya).

## Desarrollo

Requisitos: Node 20+ y, para la ventana de escritorio, Rust (`rustup`).

```bash
cd app
npm install
npm run dev        # la interfaz en el navegador: http://localhost:1420
npm run app        # la app de escritorio (Tauri) con recarga en caliente
npm run build      # comprobación de tipos + build (lo que mira la CI)
npm run instalador # instalador para el sistema en el que estás
```

Estructura: `src/views/` una pantalla por sección · `src/components/` piezas comunes (gráfico SVG propio sin
librerías, kill-switch, diálogos) · `src/lib/` cliente de la API, tipos, formato en español, notificaciones y datos de
demostración · `src-tauri/` la ventana nativa (solo permisos básicos + notificaciones; nada de archivos ni comandos).
