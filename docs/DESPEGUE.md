# DESPEGUE · poner el bot en marcha en la Surface con la app (para el Claude de quien lo pida)

Se activa cuando tu humano escribe la palabra clave **despegue**. Objetivo: dejar el bot operando en **paper** en
la Surface (Windows) **solo con la app 0.3.2 o posterior**, guiando a tu humano paso a paso. Tú no puedes tocar
la Surface (salvo que tengas herramientas del ordenador conectadas): le dices qué pulsar, de uno en uno, y le
pides captura cuando algo no cuadre. Español, frases cortas, sin tecnicismos. **No avances de paso sin que te
confirme el anterior.**

## 0. Comprobaciones tuyas antes de hablar (no se las cuentes)

1. `git fetch` y mira `docs/hechos/S39.md`, `S40.md`, `S41.md`, `S42.md` en `origin/main` (deben existir).
2. Que la Release fija tenga el instalador de Windows:
   `gh api repos/aitarder/ai-trader/releases/tags/app-ultima --jq '[.assets[].name]'` → debe salir
   `AI-Trader-Windows.exe` (y la versión en los nombres, p. ej. `AI.Trader_0.3.2_x64-setup.exe`). Si no está, mira el
   último run de *Instaladores de la app* en Actions: si está en marcha, dile que espere; si falló, lee la anotación
   del job. «The job was not started because recent account payments have failed or your spending limit…» = se
   acabaron los minutos gratis de GitHub Actions (repo privado): no es un fallo del código; díselo a tu humano
   (soluciones: subir el límite de gasto en *Billing & plans* de la organización aitarder, hacer público el repo,
   o esperar al día 1 del mes). Mientras tanto sirve la versión que haya publicada.
   - **0.3.2 o mayor**: guía de 7 pasos con botones «Instalar IB Gateway» e «Instalar Tailscale».
   - **0.3.1**: tarjeta «Este ordenador es el bot» con IB Gateway y Tailscale, pero **sin** botones de instalar ni
     guía de 7 pasos: si falta IB Gateway o Tailscale, que use «Abrir la descarga» / el enlace que enseña la app,
     lo instale con todo por defecto y pulse «Comprobar otra vez». El resto del despegue es igual.
3. `gh api 'repos/aitarder/ai-trader/pulls?state=open'`: si hay PR abiertos de la app, avísale antes de seguir.

## 1. Preparar la Surface (2 min)

- Que **cierre `motor.bat` y `panel.bat`** si están abiertos (si no, habría dos bots a la vez).
- **IB Gateway**: puede dejarlo como está; la app lo detectará. Si lo abre a mano, en **paper** (puerto 4002).
- Que tenga a mano su **usuario y contraseña de IBKR paper** y el móvil (por si IBKR pide verificación).

## 2. Instalar la app

1. En la Surface, abrir https://github.com/aitarder/ai-trader/releases/tag/app-ultima (con su sesión de GitHub)
   y descargar **`AI-Trader-Windows.exe`**.
2. Doble clic. Si sale «Windows protegió su PC»: **Más información → Ejecutar de todas formas**.
3. Si tenía una versión vieja, se instala encima sin perder nada.

## 3. Asistente: «Este ordenador es el bot»

Al abrir la app sale el asistente. En «¿Dónde corre el bot?» → **Este ordenador**. Aparece la **guía de 7 pasos**
(✓ hecho / ● ahora / ○ pendiente). Acompáñale en cada uno:

| Paso | Qué le dices | Si falla |
| --- | --- | --- |
| 1 Cuenta IBKR paper | Escribir usuario y contraseña de **paper** y guardar (van al llavero de Windows) | Comprobar que es la cuenta paper (empieza por DU) |
| 2 IB Gateway | Si sale ✓, seguir. Si no: **Instalar IB Gateway** y esperar la barra | Botón «Abrir la descarga (a mano)», instalarlo con todo por defecto y «Comprobar otra vez» |
| 3 Inicio automático (IBC) | **Preparar** (la app descarga IBC y lo configura en paper) | Captura del mensaje; ver `product_api/gateway_local.py` |
| 4 Tailscale | Si ya lo tiene con sesión, ✓. Si no: **Instalar Tailscale**, aceptar el permiso de administrador e iniciar sesión | Que abra Tailscale y compruebe que está «Connected» |
| 5 Traer mi bot | **Traer mi bot de C:\AITrader** (copia diario, estado, ajustes y `.env`; no borra nada) | Si su carpeta es otra, elegirla |
| 6 Arrancar | **Arrancar** y esperar a que Salud salga en verde (motor e IB Gateway) | Ver el registro del motor en la misma tarjeta; síntomas en `docs/MAPA_MODULOS.md` |
| 7 Invitar | *Equipo → Invitar*: generar un código y mandárselo al compañero junto con la dirección de Tailscale que enseña la app | El código caduca en 48 h y sirve una vez |

## 4. Dejarlo fino (5 min)

1. *Ajustes → tarjeta «Este ordenador es el bot»*: activar **Arrancar la app al iniciar sesión**.
2. *Ajustes → Bloqueo con PIN*: poner un PIN.
3. *Configuración del bot*:
   - **Datos y claves**: clave de **Finnhub** (noticias) y, si la tienen, de Claude.
   - **Análisis en directo**: encender `live_analysis` y `live_pro` (calendario, noticias, informes).
   - **Mercado y escáner**: encender el escáner si quieren que elija las acciones del día (si no, opera la lista fija).
   - **Avisos**: tema de ntfy; que se suscriba a ese tema en la app ntfy del móvil.
   - **Riesgo**: no tocar (decisiones #35–#43: 1–2 % por operación, 3 % diario, cortos sí, techo 8 al día).
4. Comprobar que el **capital de paper** del Panel es el que quieren (se cambia ahí mismo, pide confirmación).
5. Cerrar la ventana: la app sigue en la **bandeja** (icono junto al reloj) y el bot sigue operando.

## 5. Comprobar que funciona (en horario de bolsa: 14:30–21:00 en Canarias)

- **Salud** en verde; **Mercado en vivo** muestra activos y votos; el **Diario** apunta decisiones una vez al día, poco
  después de las 22:00 de Canarias (velas de 1 día, decisión #56), y la orden entra en la apertura siguiente.
- Al día siguiente: el informe de apertura en *Paper y real*, y avisos en el móvil.
- Recuérdale el **botón rojo Parar todo** (Panel o icono de la bandeja) y que el **dinero real sigue apagado**.

## 6. Al terminar

Dile en 3 líneas qué ha quedado funcionando y qué falta (si algo). Si arreglaste algo, rama + PR como siempre
(`CLAUDE.md`). Si algo no se pudo hacer desde la app, apúntalo en el PR como pendiente para la siguiente versión.
