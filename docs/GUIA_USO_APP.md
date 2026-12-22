# Cómo usar la app de AI Trader (para alguien que no conoce el proyecto)

AI Trader es un bot que opera en bolsa **solo**, ahora con dinero de mentira (*paper trading* en Interactive Brokers).
El bot vive en un ordenador del equipo (la Surface de Sebastián) y está encendido todo el día. **La app es la ventana
para verlo y controlarlo** desde tu ordenador o tu móvil. No hace falta saber programar.

> El dinero real está **apagado**. Para encenderlo hacen falta la confirmación de los dos responsables desde la app.

---

## Qué necesitas (una sola vez, unos 15 minutos)

| Qué | Para qué | Dónde |
| --- | --- | --- |
| La **app de AI Trader** | Ver y controlar el bot | Te la pasa Sebastián o Carlos (archivo `AI-Trader-Windows.exe`, `.dmg` de Mac o `.AppImage`/`.deb` de Linux). Si tienes acceso al repo: Releases → **app-ultima** |
| **Tailscale** (gratis) | Una red privada para llegar al bot sin abrir nada a internet | tailscale.com → Download. Inicia sesión con la cuenta a la que te invite el equipo |
| Un **código de invitación** | Entrar en el equipo | Te lo da Sebastián o Carlos desde la app (*Equipo → Invitar*). Sirve una vez y caduca en 48 h |
| (Opcional) **ntfy** en el móvil | Recibir avisos | App ntfy (Android / iPhone) |

No necesitas cuenta de Interactive Brokers, ni claves de API, ni tocar archivos: todo eso ya está en el bot.

---

## Paso 1 · Instalar Tailscale y entrar en la red del equipo

1. Instala Tailscale y abre sesión con la cuenta que te indiquen (te llegará una invitación por correo).
2. Comprueba que en la lista de equipos de Tailscale aparece **el ordenador del bot** (la Surface) en verde.

## Paso 2 · Instalar la app

- **Windows:** doble clic en `AI-Trader-Windows.exe`. Si sale «Windows protegió su PC», pulsa **Más información →
  Ejecutar de todas formas** (la app no está firmada; es normal).
- **Mac:** abre el `.dmg` y arrastra AI Trader a Aplicaciones. La primera vez: clic derecho sobre la app → **Abrir**.
  En Mac con chip de Apple usa el de Intel si no hay otro: funciona igual.
- **Linux:** `AI-Trader-Linux.AppImage` (dale permiso de ejecución) o instala el `.deb`.

## Paso 3 · Conectarte al bot desde la app (todo dentro de la app)

1. Abre la app. Sale el **asistente de conexión**.
2. En «¿Dónde corre el bot?» elige **«El del equipo»**.
3. Pulsa **«Buscar el bot del equipo»**: la app mira en tu red de Tailscale y te enseña el bot. Elígelo.
   (Si no lo encuentra, escribe la dirección que te den, del estilo `http://100.x.y.z:8765`.)
4. Escribe tu **nombre de usuario** y el **código de invitación**. Pulsa **Probar conexión**: debe salir un tick verde.
5. Pulsa **Listo**. Ya estás dentro. La app guarda tu acceso de forma segura; no tienes que volver a hacerlo.

Si alguna vez tienes que volver a entrar: pantalla de acceso → **«Unirme con código»** (pide otro código) o
**«Tengo un token»** si te han dado uno.

## Paso 4 · Proteger la app (recomendado)

*Ajustes → Bloqueo con PIN*: pon un PIN. La app se bloqueará al abrirla y tras unos minutos sin uso.

## La app en el iPhone (desde cualquier sitio)

1. En el ordenador del bot: *Ajustes → Este ordenador es el bot → En tu móvil → **Conectar mi móvil***. Sale una
   dirección (`http://100.x.y.z:8765`) y un código de un solo uso. Si Windows pregunta por el cortafuegos, permítelo.
2. En el iPhone instala **Tailscale** (App Store), entra con la **misma cuenta** que el ordenador del bot y actívalo.
3. Abre la dirección en **Safari**, pulsa *Compartir → Añadir a pantalla de inicio* y abre AI Trader **desde el icono**.
4. Escribe allí el código y un nombre (por ejemplo «iphone»). No hace falta repetirlo.

Funciona con datos móviles mientras el ordenador esté encendido y Tailscale activo en los dos. Nada se abre a internet.
Si pierdes el móvil: *Ajustes → Llaves del equipo*, revoca la suya, y quita el aparato en la web de Tailscale.

## Paso 5 · Avisos en el móvil (opcional)

En *Ajustes → Avisos* verás el **tema** de ntfy. Instala ntfy en el móvil y suscríbete a ese tema: te llegarán
operaciones, stops, informes de apertura y cierre, y errores.

---

## Qué hay en cada pantalla

**Cuenta**
- **Panel:** cómo va la cuenta, capital asignado (se puede cambiar, pide confirmación) y el botón rojo **Parar todo**.
- **Posiciones:** lo que hay abierto (compras y ventas en corto), con su stop y su objetivo.
- **Riesgo:** cuánto se podría perder en un mal día y cómo va cada límite (2 % por operación, 3 % al día, máximo de
  operaciones diarias).
- **Paper y real:** resultados de cada cuenta y «Probar» el bot en el pasado.
- **Estadísticas** y **Diario:** aciertos, ganancias netas y cada decisión con su motivo.

**Análisis**
- **Mercado en vivo:** qué mira el bot ahora, qué vota cada estrategia y qué decide.
- **Escáner:** las acciones que ha elegido hoy y por qué.
- **Gráficos:** velas con las operaciones. Botón **«Analizar este gráfico»**: dibuja soportes, resistencias, zonas de
  liquidez y la idea de operación (caja verde = objetivo, caja roja = stop). Puedes preguntar en la caja de texto.
- **Monte Carlo, Estrategias, Aprendizaje, Backtests:** cómo piensa y aprende el bot.

**Agente**
- **Preguntar al agente:** pregúntale en español por qué hizo algo. Explica; nunca da órdenes.

**Sistema**
- **Ajustes:** conexión, PIN, avisos, capital, asistente de conexión.
- **Equipo:** quién está conectado, qué ha hecho cada uno, notas compartidas, invitar y quitar accesos.
- **Salud:** si el bot, IBKR y los datos funcionan bien.

---

## Reglas de oro

1. El bot decide solo. Tú miras, preguntas y, si algo va muy mal, pulsas **Parar todo** (cierra posiciones y para).
2. No cambies el capital ni el modo sin hablarlo con el equipo: todo queda registrado con tu nombre.
3. **Dinero real:** apagado. Solo se activa si los dos responsables lo confirman en *Dinero real*.
4. El bot no promete ganar: opera cuando ve ventaja después de comisiones y corta pérdidas con stops.

## Si algo falla

| Problema | Qué hacer |
| --- | --- |
| «No se puede conectar» | ¿Tailscale encendido y con sesión? ¿La Surface aparece en verde? Si no, avisa a Sebastián |
| El código no vale | Caduca a las 48 h y sirve una vez: pide otro |
| Me he equivocado de PIN muchas veces | Espera: el tiempo de espera crece con cada fallo |
| Salud en rojo | Haz una captura y mándala al equipo |
| La app pide actualizar | Acepta; si no se puede, descarga otra vez el instalador |

---

## Novedades de la versión 0.3.0: el bot también se monta desde la app

**Si este ordenador va a ser el bot** (por ejemplo la Surface):

1. Instala la app como arriba. En el asistente elige **«Este ordenador es el bot»**.
2. *Ajustes → tarjeta «Este ordenador es el bot»*:
   - **Traer mi bot de C:\AITrader** (si ya lo tenías montado a mano: copia diario, estado y ajustes; no borra nada).
   - Pon tu **usuario y contraseña de IBKR paper** en el asistente: se guardan en el llavero.
   - **IB Gateway:** si no está instalado, la app te da el enlace oficial y los pasos; después lo arranca sola en
     paper (puerto 4002) con IBC, que la app descarga la primera vez. Si IBKR pide verificación en dos pasos,
     apruébala en el móvil.
   - **Arrancar** el bot. La app lo vigila, lo relanza si se cae y evita que el ordenador se suspenda.
     Déjala abierta (si cierras la app se para el bot).
3. *Equipo → Invitar* para dar un código a tu compañero; la app te enseña la dirección de Tailscale del bot.

**Configuración del bot** (menú *Sistema*): escáner y nº de activos, Europa, análisis en directo e informes,
riesgo (pide confirmación), estrategias aprobadas, avisos del móvil y claves (Finnhub, Claude, IBKR, ntfy).
Cada cambio se comprueba antes de guardarse, se guarda una copia del anterior y queda registrado con tu nombre;
si el bot está en marcha se reinicia solo para aplicarlo.

**Lo que sigue estando fuera de la app** (la app te lleva con un botón): instalar IB Gateway (programa oficial de
IBKR) y Tailscale, y aprobar la verificación en dos pasos de IBKR. Pendiente para la próxima versión: arranque
automático al encender el ordenador e icono en la bandeja para que el bot siga con la ventana cerrada.
