# Empezar aquí: AI Trader en tu ordenador

> **Desde cero, en una página:** [`docs/PONER_EN_MARCHA.md`](docs/PONER_EN_MARCHA.md) (Surface, Tailscale, ntfy, configuración y arranque).

AI Trader es un sistema que investiga, decide y opera en **simulación (paper)**, con reglas de riesgo que mandan
sobre todo. No promete rentabilidad: mide si hay ventaja real después de costes. **Solo opera en paper**: los puertos
de cuenta real están bloqueados en el código.

## 0. Instalar en Windows con un clic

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

## 1. Descargar

- **Lo más fácil:** en GitHub, *Releases → Última versión → `ai-trader.zip`*. Ya trae la app construida.
- O clona el repositorio (`git clone …`). En ese caso necesitas también [Node.js LTS](https://nodejs.org) para
  construir la app (el instalador lo hace solo).

## 2. Instalar (una vez)

Necesitas [Python 3.12 o más nuevo](https://www.python.org/downloads/).

| Mac | Windows | Linux |
| --- | --- | --- |
| Doble clic en **`Instalar.command`** (la primera vez: clic derecho → *Abrir*) | Doble clic en **`Instalar.bat`** | `./instalar.sh` |

Crea el entorno `.venv`, instala todo y crea tu archivo **`.env`** (tus claves; nunca se sube a GitHub).

A mano, sin instalador (no hay `requirements.txt`: las dependencias están en `pyproject.toml`), dentro de la carpeta:

```bash
pip3 install -e ".[data,sources,ibkr,api,ai]"   # solo lo de IBKR: pip3 install -e ".[ibkr]"
```

## 3. Elegir el modelo del agente (chat y laboratorio)

Abre `.env` con cualquier editor de texto y elige **una** opción:

**a) Claude por API.** Saca una clave en [console.anthropic.com](https://console.anthropic.com) (*API keys*):

```ini
AI_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
```

El gasto tiene un tope mensual en `config/engine_ai.example.yaml` (`monthly_budget_usd`).

**b) Modelo local, gratis y sin internet.** Instala [Ollama](https://ollama.com), ejecuta `ollama pull llama3.1`
y pon:

```ini
AI_PROVIDER=local
LOCAL_LLM_URL=http://localhost:11434/v1
LOCAL_LLM_MODEL=llama3.1
```

Vale cualquier servidor compatible con la API de OpenAI (LM Studio: `http://localhost:1234/v1`, llama.cpp, vLLM…).
Si pide clave, ponla en `LOCAL_LLM_API_KEY`.

El agente **solo explica y propone**: nunca da órdenes. Cada operación la decide el motor, con el riesgo encima.

## 4. Conectar Interactive Brokers en paper (para que opere)

1. Abre **TWS** (o IB Gateway) e inicia sesión en tu cuenta **paper** (empieza por `DU`).
2. *Configuración → API → Ajustes*: marca **Enable ActiveX and Socket Clients** y deja el puerto **7497**
   (IB Gateway en paper: 4002). Desmarca *Read-Only API*.
3. En `.env`: `IBKR_PORT=7497` y `IBKR_ACCOUNT=DU…` con tu cuenta paper.

Sin IBKR también puedes usarlo todo menos operar: la app, los backtests, el Monte Carlo y el chat.

Comprueba que IBKR acepta los stops del sistema (órdenes de prueba lejos del precio, que se cancelan solas):

```bash
python3 -m tools.probar_stops_ibkr                       # TRAIL en SPY y STP LMT en BTC
python3 -m tools.probar_stops_ibkr --stplmt-accion AAPL  # si la paper no tiene datos de cripto
```

## 5. Arrancar

| Mac | Windows | Linux |
| --- | --- | --- |
| Doble clic en **`Arrancar.command`** | Doble clic en **`Arrancar.bat`** | `./arrancar.sh` |

Se abre **http://127.0.0.1:8765** en el navegador. Si TWS en paper está abierto, el motor arranca a la vez y opera
mientras algún mercado esté abierto (lo que hace queda en `engine_state/motor.log` y en el *Diario* de la app).
Cierra la ventana (o Ctrl+C) para pararlo todo. **Parar todo** en la app activa el kill-switch.

Solo mirar, sin motor: `Arrancar.command --sin-motor` desde el Terminal (o `python -m tools.arrancar --sin-motor`).

**Con el ordenador apagado:** el motor puede operar en paper desde otro ordenador siempre encendido, con IB Gateway
que entra solo. Guías: un ordenador con Windows sin borrar nada ([`servidor/GUIA_WINDOWS.md`](servidor/GUIA_WINDOWS.md)),
un ordenador viejo con Ubuntu ([`servidor/GUIA_ORDENADOR_CASA.md`](servidor/GUIA_ORDENADOR_CASA.md)) o un servidor en la nube
([`servidor/GUIA_SERVIDOR.md`](servidor/GUIA_SERVIDOR.md)).

## Qué hay en la app

| Sección | Para qué |
| --- | --- |
| Panel, Posiciones, Estadísticas, Diario | La cuenta, lo abierto con sus stops, aciertos y pérdidas netos, cada decisión con su motivo |
| **Gráficos** | Velas al estilo TradingView con entradas, salidas, stops, decisiones e indicadores de cada estrategia |
| **Monte Carlo** | Futuros posibles de la cuenta y de cada activo; caída máxima contra el límite de riesgo |
| Estrategias, Backtests | Quién vota y cuánto pesa; probar con el pasado, backtests guardados e informes de validación |
| Preguntar al agente | Chat con tu modelo (Claude o local) sobre la cuenta y el diario |
| Ajustes | Conexión, capital asignado, modo y tema; **modo demostración** para enseñarla sin nada conectado |

También hay app de escritorio (Mac/Windows): ver [`app/README.md`](app/README.md).

## Datos para backtests sin IBKR

```bash
.venv/bin/python -m tools.validar_todo --solo-descargar   # Windows: .venv\Scripts\python -m tools.validar_todo --solo-descargar
```

Descarga gratis (Yahoo, CCXT) ETF, índices y cripto. Después: *Backtests → Lanzar backtest*.

## Si algo falla

- **"Hace falta Python 3.12"**: instala la última versión de python.org y vuelve a abrir el instalador.
- **El motor no arranca**: TWS no está abierto en paper o la API no está activada en el puerto de `.env`.
- **Error 10197 "No hay datos de mercado durante sesiones competidoras en directo"**: tienes la cuenta REAL abierta
  en otro sitio (TWS, web o la app del móvil) y IBKR no da datos a la paper. Cierra esa sesión, o sigue igual: el
  sistema usa entonces el último cierre del histórico (la cripto, el precio en vivo gratis de Coinbase/Kraken).

## Precios en vivo gratis

- **Cripto:** sin hacer nada. El sistema valora la cripto con el precio en vivo de las APIs públicas de Coinbase
  (y Kraken si Coinbase falla), sin clave ni coste. Las órdenes siguen yendo por IBKR. Para apagarlo:
  `PRECIOS_CRIPTO_PUBLICOS=0` en `.env`.
- **Bolsa de EE. UU.:** con una cuenta IBKR **Pro**, la suscripción gratuita *US Real-Time Non Consolidated
  Streaming Quotes (IBKR-PRO)* (Cboe One + IEX) da precio en vivo. Para que llegue a la paper: en el Portal del
  Cliente, (1) *Ajustes → Suscripciones de datos de mercado*, activa esa suscripción (0 USD) en la cuenta real;
  (2) *Ajustes → Cuenta paper*, marca *Compartir datos de mercado en tiempo real con la cuenta paper* (tarda
  hasta 24 h); (3) no tengas la cuenta real abierta en otro sitio mientras corre el bot (si no, error 10197 y no
  llega nada). Si no hay datos en vivo, el sistema usa los diferidos y, si tampoco, el último cierre, solo.
- El diario apunta de dónde sale el precio de cada posición cuando cambia, p. ej. `precio de BTC/USD: coinbase`,
  `precio de SPY: ibkr_vivo`, `ibkr_diferido` o `ibkr_ultimo_cierre`.
- **"descuadre de posiciones con IBKR … libro 0 vs IBKR 1000"**: la cuenta paper ya tenía acciones de antes que el
  sistema no compró. Si no son suyas, ponlas en `.env` (`IBKR_IGNORAR=NVDA`) o arranca con
  `python3 -m engine.live --bucle --ignorar NVDA`: el sistema no las toca ni cuentan en su capital. Si quieres que
  las gestione él: `--adoptar-posiciones` (su coste sale del capital del sistema).
- **Error 322 "ReqConfig" u "open orders request timed out"** al conectar: avisos de TWS sin importancia.
- **El chat dice "no disponible"**: falta la clave en `.env`, o Ollama no está abierto (`ollama serve`).
- **Mac dice que no puede abrir el archivo**: clic derecho → *Abrir* → *Abrir*.
