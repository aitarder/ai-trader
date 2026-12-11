# El bot en un ordenador con Windows, sin borrar nada (p. ej. tu Surface)

El ordenador sigue con su Windows, tus archivos y tus programas. Solo se le añade **IB Gateway**, que entra solo en
IBKR **paper** gracias a **IBC**, y el **motor**, que opera aunque tu Mac esté apagado. Los dos arrancan solos cada
vez que se enciende el ordenador, y el ordenador no se duerme mientras está enchufado.

No pagas nada; solo gasta la luz (una Surface, unos 1-2 € al mes).

Tiempo: unos 45 minutos la primera vez.

---

## 0. Antes de empezar

- **Windows 10 u 11** con procesador **Intel o AMD** (en *Configuración* → *Sistema* → *Información* →
  *Procesador*). Si pone **Snapdragon** o **Microsoft SQ1/SQ2** (Surface ARM), avisa antes de seguir: en esas IB
  Gateway funciona emulado y no está probado.
- **4 GB de RAM** como mínimo (8 GB mejor) y unos 5 GB libres de disco.
- **Surface Pro 7:** vale (todas llevan Intel de 10.ª generación). Si es la de 4 GB, cierra los demás programas
  cuando la dejes operando. Como va a estar siempre enchufada, activa el **límite de batería** para cuidarla:
  apágala, mantén **subir volumen** y pulsa encendido → *Boot configuration* → *Advanced options* →
  **Enable Battery Limit mode** → *Exit*. La batería se queda al 50 % y sigue sirviendo de reserva ante un corte.
- El ordenador tiene que quedarse **encendido y enchufado**. Puedes cerrar la tapa y bloquearlo; no lo apagues ni
  cierres la sesión.
- Ten a mano el **usuario y la contraseña de tu cuenta paper** de IBKR (distintos de los de la real: Portal de
  IBKR → *Configuración* → *Cuenta de paper trading*) e **IBKR Mobile** en el móvil.
- No abras TWS ni IB Gateway con el usuario paper en otro ordenador mientras este funcione: IBKR solo deja una
  sesión por usuario y se echarían el uno al otro.

---

## 1. Instalar Python 3.12 (5 minutos)

La web de Python ofrece ahora dos cosas; cualquiera de las dos vale:

- **Python Install Manager** (lo que sale primero, `python-manager-….msix`): instálalo. Luego abre **PowerShell**
  (botón Inicio, escribe *PowerShell*, Intro) y escribe:

  ```powershell
  py install 3.12
  ```

  Si pregunta algo, contesta `y`. (Aunque el gestor traiga una versión más nueva, el bot usa la 3.12: es la que
  tiene todas las librerías.)
- **Instalador clásico** de Python 3.12 (en <https://www.python.org/downloads/windows/>, *Windows installer
  (64-bit)* de una versión 3.12.x): ábrelo y, **antes de pulsar *Install Now***, marca abajo
  **"Add python.exe to PATH"**.

## 2. Instalar IB Gateway (5 minutos)

1. En la web de Interactive Brokers busca **IB Gateway** → versión **Stable** → **Windows** y descarga el
   instalador (enlace directo en <https://www.interactivebrokers.com/en/trading/ibgateway-stable.php>).
2. Ábrelo y deja todo como viene (se instala en `C:\Jts`). **No hace falta abrirlo ni entrar**: lo hará IBC solo.

## 3. Descargar AI Trader (5 minutos)

1. En la Surface, entra en GitHub con tu cuenta → el repositorio → a la derecha, **Releases** → **ultima** →
   descarga **`ai-trader.zip`**. (Este paquete ya trae la app construida; el botón *Code → Download ZIP* también
   sirve para el bot, pero entonces el panel necesita Node.js.)
2. Abre *Descargas*, clic derecho en `ai-trader.zip` → **Extraer todo…** → en la ruta escribe
   **`C:\AITrader`** → *Extraer*.

   Queda una carpeta `C:\AITrader\ai-trader`. (Mejor ahí que en *Documentos* o el *Escritorio*: OneDrive no se
   pondrá a sincronizar los archivos del bot.)

## 4. Preparar el ordenador (10 minutos)

1. Abre `C:\AITrader\ai-trader\servidor\windows` y haz **doble clic en `Preparar_servidor_Windows.bat`**.
   - Si sale *"Windows protegió su PC"*: **Más información** → **Ejecutar de todas formas**.
2. El preparador hace solo, por orden:
   1. Instala AI Trader con Python (la primera vez, unos minutos).
   2. Comprueba que IB Gateway está instalado.
   3. Descarga **IBC** (el programa que mete tu usuario y contraseña en IB Gateway y lo reinicia cada día).
   4. Te pregunta **usuario, contraseña y número de la cuenta PAPER** (Intro = `DUR933797`). Se guardan solo en este
      ordenador, en un archivo que solo tu usuario de Windows puede leer y que OneDrive no sube.
      Además deja el motor en el puerto paper **4002** e ignora tus **NVDA** previas (`IBKR_IGNORAR=NVDA`).
   5. Quita el reposo mientras está enchufado (también al cerrar la tapa). La pantalla sí se apaga a los 5 minutos.
   6. Crea dos tareas que arrancan solas al iniciar sesión: **"AI Trader - IB Gateway"** y **"AI Trader - Motor"**,
      y las arranca ya.
3. **Mira el móvil:** si IBKR Mobile pide aprobar el inicio de sesión, apruébalo. Verás una ventana de IB Gateway
   que entra sola.

## 5. Que Windows entre solo al encender (5 minutos)

IB Gateway necesita una sesión de Windows abierta. Para que, tras un reinicio (actualizaciones, corte de luz), entre
sola sin que tengas que escribir la contraseña:

1. Si entras con **PIN o huella**: *Configuración* → *Cuentas* → *Opciones de inicio de sesión* → desactiva
   **"Para mayor seguridad, permitir solo el inicio de sesión de Windows Hello…"**.
2. Descarga **Autologon** de Microsoft: <https://learn.microsoft.com/sysinternals/downloads/autologon> →
   *Download Autologon* → extrae el ZIP → abre **`Autologon64.exe`** → *Agree*.
3. Comprueba *Username* (tu usuario) y *Domain*, escribe la **contraseña de tu cuenta de Windows** (si usas cuenta
   Microsoft, la contraseña de esa cuenta, no el PIN) → **Enable**.
4. Reinicia el ordenador para probarlo: debe entrar solo en el escritorio y, al minuto, abrirse IB Gateway.

Después puedes **bloquearlo con Windows + L**: el bot sigue funcionando con la pantalla bloqueada.

> Autologon guarda la contraseña cifrada en Windows. Quien tenga el ordenador en las manos podría usarlo al
> encenderlo; déjalo en un sitio de casa de confianza.

## 6. Comprobar que funciona

**Avisos normales la primera vez** (no son errores): una ventana **«Login Messages»** de IB Gateway (ciérrala) y un
aviso del **cortafuegos de Windows** para Java/Zulu (pulsa **Cancelar**: el motor está en el mismo ordenador y no
hace falta abrir nada a la red).

- **IB Gateway:** su ventana debe estar abierta y conectada (sin pedir usuario).
- **Motor:** abre `C:\AITrader\ai-trader\engine_state\motor.log` con el Bloc de notas. Con los mercados cerrados
  verás `mercados cerrados, esperando`: es lo correcto. Con la bolsa abierta, pasos con equity y decisiones.
- **Panel:** doble clic en `servidor\windows\Ver_panel.bat` abre la app en el navegador (dinero, posiciones,
  diario, **Parar todo**). Ese panel no lanza un segundo motor.

Ya puedes apagar el Mac.

## 7. Ver el panel desde el Mac y el móvil, como una app (15 minutos, opcional)

El panel se queda **siempre encendido** en la Surface y lo abres desde tu Mac (un icono en el Dock) o tu móvil (un
icono en la pantalla de inicio), estés en casa o fuera. Nada se abre a internet: solo tus aparatos llegan a él, por
**Tailscale** (una red privada gratuita), y además pide una contraseña (el *token*). Ves lo mismo que en la Surface:
dinero, posiciones, diario, estadísticas y **Parar todo**.

1. **Tailscale en los tres aparatos**, con **la misma cuenta** (por ejemplo, tu cuenta de Google) en todos:
   - **Surface:** <https://tailscale.com/download/windows> → instálalo → clic en su icono (abajo a la derecha,
     junto al reloj) → *Log in*.
   - **Mac:** <https://tailscale.com/download/mac> (o la App Store) → ábrelo → *Log in*. Deja marcado que arranque
     al iniciar el Mac.
   - **Móvil:** la app **Tailscale** de la App Store o Google Play → *Log in* → activa el interruptor.
2. **En la Surface**, doble clic en **`servidor\windows\Preparar_panel_remoto.bat`**:
   - Te pregunta tu nombre (Intro = `sebas`) y te crea una contraseña larga (*token*).
   - Windows pide permiso de administrador para el Firewall: pulsa **Sí**.
   - Al final enseña la **dirección** (algo como `http://100.101.102.103:8765`) y el **token** (ya copiado; pégalo
     en una nota privada o envíatelo a ti mismo por un chat privado). No para el motor.
3. **En el Mac**, abre esa dirección en **Safari**. Verás "Sin conexión con el motor: el token no coincide": es lo
   normal la primera vez.
   1. Menú **Archivo → Añadir al Dock…** → *Añadir*. Aparece **AI Trader** en el Dock y en Launchpad: a partir de
      ahora se abre como una app, en su propia ventana. (Necesita macOS 14 Sonoma o más nuevo.)
   2. Abre AI Trader desde el Dock → **Ajustes → Servidor del equipo**: la URL ya está puesta; escribe tu usuario
      (`sebas`) y pega el token → **Guardar y probar conexión**. Debe decir **«Conectado como sebas»**.
4. **En el móvil** (con Tailscale activado), abre la misma dirección:
   - **iPhone:** en Safari, botón **Compartir → Añadir a pantalla de inicio**. Ábrelo desde ese icono y repite lo
     de *Ajustes → Servidor del equipo*.
   - **Android:** en Chrome, menú **⋮ → Añadir a pantalla de inicio** (o *Instalar aplicación*), y lo mismo.

Si un día no conecta: mira que Tailscale esté encendido en el Mac o el móvil y que la Surface esté encendida. Lo que
hace el panel se apunta en `engine_state\panel.log`. Para quitarlo: Programador de tareas → borra "AI Trader -
Panel".

> En la Surface, `Ver_panel.bat` sigue funcionando; desde que existe el token, también te lo pedirá ahí la primera vez
> (*Ajustes → Conexión*).

---

## Día a día

| Quiero… | Hago |
| --- | --- |
| Ver qué hace el motor | Abrir `engine_state\motor.log` o el panel (`Ver_panel.bat`, o el icono AI Trader del Mac o del móvil, paso 7) |
| **Freno de emergencia** (no entra nada y cierra las posiciones del bot) | Panel → **Parar todo** |
| Quitar el freno | Panel → *Reanudar* |
| Parar el bot un rato | Programador de tareas → *Biblioteca* → "AI Trader - Motor" → **Finalizar** (y "AI Trader - IB Gateway" si quieres) |
| Volver a arrancarlo | Reiniciar el ordenador, o en el Programador de tareas → **Ejecutar** |
| Cambiar un ajuste del motor | Editar `C:\AITrader\ai-trader\.env` o `config\live.yaml` y reiniciar el ordenador |

- **Reinicio diario:** IB Gateway se reinicia cada día a las **06:15** sin pedir nada en el móvil.
- **Una vez por semana** (normalmente el domingo) IBKR obliga a un inicio de sesión completo: si te llega un aviso a
  IBKR Mobile, apruébalo. Si no lo apruebas, IBC lo vuelve a intentar.
- **Actualizaciones de Windows y cortes de luz:** al volver, Windows entra solo (paso 5) y las dos tareas arrancan.
  La Surface no se enciende sola tras un corte largo que agote la batería: déjala siempre enchufada y, si pasara,
  pulsa el botón de encendido.

## Actualizar a una versión nueva

1. Descarga otra vez `ai-trader.zip` de *Releases → ultima* y extráelo en **`C:\AITrader`** igual que en el paso 3. Si pregunta, elige
   **Reemplazar los archivos**. Tu `.env`, el diario y el estado no vienen en el ZIP, así que no se tocan.
2. Vuelve a hacer doble clic en `Preparar_servidor_Windows.bat` (no vuelve a pedir la contraseña) y listo.

## Operar durante toda la sesión (velas de 1 h)

Desde la versión con el bloque S24, el motor decide **cada hora** durante la sesión de EE. UU. (velas de 1 h que
cierran a las 16:30, 17:30... 22:00 en Canarias) en vez de una vez al día, sobre 10 ETF (bolsa de EE. UU., mundo,
emergentes, bonos, oro y sectores). Viene así por defecto.

- Tras actualizar (apartado anterior), **si tienes `config\live.yaml`** (una copia tuya), ábrelo y deja como en
  `config\live.example.yaml`: `source: "yahoo:1h"` en cada activo y la línea `store_path: data_store/bars_1h`. Si no
  tienes ese archivo, no hagas nada.
- La primera vez descarga solo unos 2 años de velas de 1 h (unos segundos) en `data_store\bars_1h`; las velas
  diarias de `data_store\bars` no se tocan.
- Si en `config\live.yaml` pones `yahoo:1h` pero olvidas `store_path`, el motor no arranca y en `motor.log` explica
  qué falta (así nunca mezcla velas diarias y de 1 h).
- **Volver a una decisión al día:** `source: yahoo` en cada activo y borra la línea `store_path`.
- **Validar las estrategias en 1 h** (con IB Gateway abierto; tarda horas la primera vez):
  `.venv\Scripts\python.exe -m tools.validar_todo --marco 1h --descargar`. El informe queda en
  `reports\validacion_1h_<fecha>.md`.

## Cambiar la contraseña de la paper

Borra el archivo `%LOCALAPPDATA%\IBC\config-aitrader.ini` (pega esa ruta en la barra del Explorador) y vuelve a
ejecutar `Preparar_servidor_Windows.bat`: te la vuelve a pedir.

## Quitarlo todo

Programador de tareas → borra "AI Trader - IB Gateway" y "AI Trader - Motor"; Autologon → **Disable**; borra
`C:\AITrader` y `%LOCALAPPDATA%\IBC`, y desinstala IB Gateway desde *Configuración* → *Aplicaciones*.

---

## Si algo va mal

| Lo que ves | Qué hacer |
| --- | --- |
| El preparador dice que no hay Python o no crea `.venv` | En PowerShell: `py install 3.12` (o reinstala Python 3.12 marcando **"Add python.exe to PATH"**) y repite. |
| *No encuentro IB Gateway en C:\Jts\ibgateway* | Instala IB Gateway **Stable** para Windows (paso 2) con la ruta por defecto. |
| IB Gateway pide usuario y contraseña a mano | Usuario o contraseña de la **paper** mal: ver "Cambiar la contraseña de la paper". |
| IB Gateway espera el 2FA | Aprueba en IBKR Mobile. |
| *Existing session* / se desconecta solo | Has entrado con el usuario paper en otro sitio (TWS en el Mac, web). Ciérralo. |
| `motor.log` repite `sin conexión con IBKR en 127.0.0.1:4002` | IB Gateway aún no ha entrado o está en su reinicio diario. Se arregla solo. |
| `motor.log` dice **Motor PARADO** | Lee el mensaje de encima: casi siempre un descuadre de posiciones. Añade el símbolo a `IBKR_IGNORAR` en `.env` (separado por comas) y reinicia el ordenador. |
| Tras reiniciar, Windows pide la contraseña | Repite el paso 5 (Autologon) y revisa lo de Windows Hello. |
| El ordenador se ha dormido | Comprueba que estaba **enchufado** y vuelve a ejecutar el preparador (paso 4). |
| Tras reiniciar no hay internet | La red Wi-Fi está en «conectar manualmente»: *Configuración* → *Red e Internet* → *Wi-Fi* → tu red → marca **Conectar automáticamente**. |
| Se abre un navegador u otro programa solo al entrar | No es el bot (el bot no abre ventanas del navegador). Mira *Configuración* → *Aplicaciones* → *Inicio* y desinstala lo que no reconozcas (en la Surface de Sebastián era «OneStart»). |
