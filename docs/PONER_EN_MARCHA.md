# Ponerlo en marcha desde cero (versión del 14-12-2026)

Guía corta. El detalle de cada paso está en `servidor/GUIA_WINDOWS.md` (Surface) y `docs/INSTALAR.md` (app).
Todo arranca en **paper** (dinero simulado). El **dinero real viene apagado** y solo se enciende si Carlos y Sebastián
lo confirman los dos desde la app (decisión #42).

## Qué va en cada aparato

| Aparato | Qué hace | Qué instalar |
|---|---|---|
| **Surface (Windows)** | Bot 24 h: IB Gateway + motor + panel | `ai-trader.zip` de la Release **ultima** |
| **Mac, otro PC o Linux** | Ver y controlar el bot | App de escritorio de la Release **app-ultima** (opcional) |
| **Móvil** | Ver el panel y recibir avisos | Apps **Tailscale** y **ntfy** |

## 1. Surface: instalar el bot (30 min, una vez)

1. Instala **Python 3.12** (python.org, marca *Add python.exe to PATH*) e **IB Gateway** (versión *Stable*).
2. GitHub → **Releases → ultima** → descarga `ai-trader.zip` → *Extraer todo* en **`C:\AITrader`**.
3. Doble clic en `C:\AITrader\ai-trader\servidor\windows\Preparar_servidor_Windows.bat`. Pide usuario, contraseña
   y cuenta **PAPER** de IBKR (empieza por `DU`), deja el puerto paper **4002** y crea las tareas que arrancan
   IB Gateway y el motor al encender. Si IBKR Mobile pide aprobar el inicio de sesión, apruébalo.
4. Para que entre sola tras un reinicio: **Autologon** de Microsoft (paso 5 de `servidor/GUIA_WINDOWS.md`).

**¿Ya lo tenías instalado?** Descarga el ZIP nuevo, extráelo encima en `C:\AITrader` (*Reemplazar*) y vuelve a
ejecutar `Preparar_servidor_Windows.bat`. Tu `.env`, el diario y el estado no se tocan.

## 2. Surface: copias locales de `config/*.yaml` (importante)

El bot lee `config/<nombre>.yaml` si existe y, si no, `config/<nombre>.example.yaml`. Las copias locales **no se
actualizan** con el ZIP, así que esconden las novedades. Mira qué tienes en `C:\AITrader\ai-trader\config\`:

- **Si no hay ningún `.yaml` sin `.example`:** no hagas nada, ya usa todo lo nuevo.
- **Si hay copias** (p. ej. `live.yaml`, `risk_limits.yaml`, `portfolio.yaml`): renómbralas a `*.yaml.viejo` y
  copia otra vez solo lo que cambiaste a propósito (cuenta, capital, activos) sobre una copia del `.example`.
  Lo nuevo de esta versión que debe llegarte:
  - `risk_limits`: `max_exposure_by_class` (ETF e índices **60 %**, decisión #45), `drawdown_scaling`, `reentry_cooldown_hours: 72`,
    `kill_switch_auto: false`.
  - `portfolio`: `stop.atr_multiple: 3.0` y `stop.min_distance: 0.025` (decisión #45, S43).
  - `live`: `live_pro.calendar: true` (calendario macro encendido, S43) y sección `realtime` (motor en tiempo real; viene **apagado**, `enabled: false`).
  - `ml`: `min_trades: 30`. `execution`: salidas parciales encendidas.
- **`config/real.yaml` no lo crees.** Sin él, el dinero real está bloqueado.

Opcional: para que el motor en tiempo real use el escáner del día, pon `realtime: enabled: true` en `config/live.yaml`
y `enabled: true` en `config/scanner.yaml` (copias de sus `.example`). Sin eso trabaja con el universo fijo.

## 3. Ver el panel desde el Mac y el móvil con Tailscale (15 min)

1. Instala **Tailscale** en la Surface, el Mac y el móvil, con **la misma cuenta** en los tres.
2. En la Surface: doble clic en `servidor\windows\Preparar_panel_remoto.bat` → te da una **dirección**
   (`http://100.x.x.x:8765`) y un **token**. Guárdalos en un sitio privado.
3. En el Mac abre la dirección en Safari (*Archivo → Añadir al Dock*), o usa la app de escritorio; en el móvil,
   *Añadir a pantalla de inicio*. Luego **Ajustes → Servidor del equipo**: usuario `sebas` + token →
   *Guardar y probar*. Debe decir «Conectado como sebas». El botón **Buscar el bot en Tailscale** rellena la URL solo.

## 4. Avisos en el móvil con ntfy (5 min)

1. Instala la app **ntfy** en el móvil y suscríbete a un tema largo e inventado (p. ej. `ai-trader-sebas-7Hq29xLp`).
2. En la Surface, edita `C:\AITrader\ai-trader\.env` y pon `NTFY_TEMA=` con ese mismo nombre. Reinicia.
3. En el panel: **Ajustes → Avisos en el móvil → Probar**. Te llega un aviso: listo.

## 5. Arrancar y comprobar

- Reinicia la Surface: entra sola, abre IB Gateway y el motor.
- `C:\AITrader\ai-trader\engine_state\motor.log`: con la bolsa cerrada dice `mercados cerrados, esperando`
  (correcto); con la bolsa abierta (15:30–22:00 en Canarias), pasos con equity y decisiones.
- En el panel: dinero, posiciones, diario, pantallas nuevas (Mercado, Escáner, Riesgo, Paper frente a real) y
  **Parar todo** (freno de emergencia: no entra nada y cierra lo del bot).
- El bot avisa en lenguaje llano en `engine_state/avisos.jsonl` y en el móvil (ntfy).

## 6. App de escritorio (Mac, Windows, Linux)

Release **app-ultima** (versión 0.2.0): `AI-Trader-Windows.exe`, `AI-Trader-Mac-AppleSilicon.dmg`,
`AI-Trader-Mac-Intel.dmg`, `AI-Trader-Linux.AppImage` / `.deb`. Cómo abrirlos sin firma: `docs/INSTALAR.md`.
Lleva su propio servidor dentro; para controlar el bot de la Surface úsala con *Ajustes → Servidor del equipo*.

## Si algo falla

Abre `docs/MAPA_MODULOS.md`: por síntoma dice qué log y qué módulo mirar. Lo más habitual:
- **El motor no arranca:** al final de `motor.log` explica qué falta (casi siempre una copia vieja de `config/*.yaml`).
- **Sin conexión con IBKR:** ventana de IB Gateway abierta y conectada; puerto 4002 en `.env`.
- **El panel no conecta desde fuera:** Tailscale encendido en los dos aparatos y la Surface encendida.
