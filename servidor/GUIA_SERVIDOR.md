# El bot en un servidor en la nube (sin tener el Mac encendido)

Con esta guía el motor opera en **IBKR paper** las 24 horas en un ordenador alquilado en internet (un "servidor" o
VPS). Tu MacBook solo se usa unos minutos para instalarlo; después puede estar apagado y no gasta nada de batería.

Qué corre en el servidor:

- **IB Gateway** (la versión sin pantalla de TWS), con **IBC**, que mete tu usuario y contraseña solo y lo reinicia
  cada día.
- **El motor**: `python -m engine.live --bucle`, que se vuelve a lanzar solo si se cae o si el servidor se reinicia.
- **Solo paper**: el servidor está fijado en modo paper, se niega a arrancar con una cuenta que no empiece por `DU` y
  el código bloquea los puertos de dinero real.

> **¿Tienes un ordenador viejo en casa?** Es gratis y no depende de que un proveedor te acepte la cuenta:
> [`GUIA_ORDENADOR_CASA.md`](GUIA_ORDENADOR_CASA.md) (incluye Microsoft Surface).

Tiempo: unos 40 minutos la primera vez. Coste: **0 €** con Oracle Cloud *Always Free* (abajo el detalle y cómo
asegurarte de que nunca te cobran).

---

## 0. Qué servidor usar: Oracle Cloud *Always Free* (gratis para siempre)

> **Probado el 7 de diciembre de 2026: a Sebastián, Oracle no le dejó terminar el registro** (le mandó a atención
> al cliente). Por eso la opción elegida es el ordenador de casa ([`GUIA_ORDENADOR_CASA.md`](GUIA_ORDENADOR_CASA.md)).
> Esta guía queda como alternativa si Oracle acepta la cuenta más adelante, o con Hetzner (de pago, al final).

Oracle regala de forma permanente, sin fecha de caducidad, un servidor **ARM (Ampere A1)** de hasta 2 procesadores
y 12 GB de memoria. Al bot le basta con **1 procesador y 6 GB**: IB Gateway (con IBC) y el motor funcionan en ARM
(la imagen de IB Gateway y todas las librerías de Python tienen versión ARM).

**La tarjeta.** Al registrarte, Oracle pide una tarjeta **solo para comprobar que eres una persona**: hace una
retención de prueba de 1 € o 1 $ que se devuelve sola. No te cobra nada mientras:

1. **No pulses nunca "Upgrade to Pay As You Go" / "Actualizar a pago por uso".** Mientras la cuenta sea *Free Tier*,
   Oracle no puede cobrarte: si algo se saliera de lo gratis, simplemente se para, no se factura.
2. Al crear el servidor, compruebes que pone **"Always Free-eligible"** (lo verás en el paso 3).
3. Los primeros 30 días Oracle te da además 300 $ de crédito de prueba. No los necesitas. Al acabar, la cuenta
   vuelve sola a *Always Free* y el servidor gratis sigue funcionando.

**Dos cosas que debes saber (por honestidad):**

- **Servidor "ocioso".** Oracle puede **parar** un servidor gratuito si durante 7 días usa menos del 20 % de
  procesador, red **y** memoria a la vez. El bot usa poco procesador, por eso se elige 1 procesador y **6 GB**
  (no 12): IB Gateway y el motor ocupan más del 20 % de esa memoria. Si aun así Oracle lo parase, no se borra
  nada: en la consola de Oracle pulsas **Start / Iniciar** y todo arranca solo.
- **"Out of capacity".** A veces Oracle no tiene servidores ARM libres en tu región en ese momento. Prueba otro
  *Availability domain* en el mismo formulario o inténtalo unas horas después.

> El proveedor de nube definitivo sigue siendo una decisión de Carlos y Sebastián. Nada depende de Oracle: si un día
> se cambia, se repiten los pasos 3 a 6 en el nuevo servidor (al final hay una alternativa de pago, Hetzner).

---

## 1. Antes de empezar (5 minutos)

1. **Usuario de la cuenta paper.** La cuenta paper (DUR933797) tiene su **propio usuario y contraseña**, distintos
   de los de tu cuenta real. Los ves en el Portal de IBKR → *Configuración* → *Cuenta de paper trading*. Si no
   recuerdas la contraseña, ahí mismo puedes cambiarla.
2. **IBKR Mobile** en el móvil, por si IBKR pide aprobar el inicio de sesión (doble factor, "2FA").
3. **No abras TWS ni IB Gateway con el usuario paper en el Mac** mientras el servidor esté funcionando: IBKR solo
   deja una sesión por usuario y se echarían el uno al otro. (Con tu usuario real sí puedes entrar, pero entonces
   los precios de la paper pueden llegar con retraso; el motor ya lo tiene en cuenta y usa precios diferidos.)

---

## 2. Crear tu "llave" para entrar al servidor (en el Mac, 2 minutos)

En vez de contraseña, el servidor se abre con una llave que solo está en tu Mac. Abre **Terminal**
(Cmd + espacio, escribe *Terminal*, Intro) y pega esto:

```bash
ssh-keygen -t ed25519
```

Pulsa **Intro tres veces** (acepta el sitio por defecto; la frase de paso puedes dejarla vacía). Luego copia la
parte pública de la llave al portapapeles:

```bash
pbcopy < ~/.ssh/id_ed25519.pub
```

(Si te dice que ya existe la llave, no la sobrescribas: contesta `n` y pasa directamente al `pbcopy`.)

---

## 3. Crear el servidor gratis en Oracle Cloud (15 minutos)

1. Entra en <https://www.oracle.com/cloud/free/> → **Start for free / Empieza gratis**. Rellena tus datos, el
   correo y la tarjeta (solo verificación, ver paso 0).
   - **Home region (región principal):** elige **Spain Central (Madrid)** o **Germany Central (Frankfurt)**.
     **No se puede cambiar después** y solo ahí tendrás el servidor gratis.
2. Ya dentro de la consola: menú ☰ → **Compute** → **Instances** → **Create instance**.
   - **Name:** `aitrader`.
   - **Image and shape → Edit:**
     - *Image* → **Change image** → **Canonical Ubuntu** → versión **24.04** → *Select image*.
     - *Shape* → **Change shape** → **Ampere** → **VM.Standard.A1.Flex** → **1 OCPU** y **6 GB** de memoria →
       *Select shape*. Debe aparecer la etiqueta **Always Free-eligible**.
   - **Networking:** deja lo que viene (crea una red nueva) y que tenga **dirección IP pública**
     (*Assign a public IPv4 address*: sí).
   - **Add SSH keys:** elige **Paste public keys** y pega (Cmd + V) lo que copiaste en el paso 2.
   - **Boot volume:** déjalo por defecto (unos 47-50 GB; hasta 200 GB es gratis).
   - Pulsa **Create**.
3. En 1-2 minutos el servidor pasa a **Running** (verde). En *Instance access* verás la **Public IP address**
   (algo como `130.61.12.34`). Cópiala: la usarás donde pone `TU_IP`. El usuario es **`ubuntu`**.
4. Si sale *Out of capacity*: cambia el *Availability domain* (AD-1, AD-2, AD-3) arriba del formulario y vuelve a
   pulsar *Create*, o prueba más tarde.

## 4. Subir el programa al servidor (en el Mac, 2 minutos)

1. En GitHub, en la página del repositorio: botón verde **Code** → **Download ZIP**. Se guarda en *Descargas* como
   `ai-trader-main.zip`. No hace falta descomprimirlo. (Si usas Safari y en *Descargas* aparece una carpeta en vez
   del `.zip`: Safari → Ajustes → General → desmarca *Abrir archivos "seguros" después de descargarlos* y descárgalo
   otra vez.)
2. En **Terminal**, cambia `TU_IP` por tu IP y pega:

```bash
scp ~/Downloads/ai-trader-main.zip ubuntu@TU_IP:
```

La primera vez pregunta *"Are you sure you want to continue connecting?"*: escribe `yes` e Intro.

---

## 5. Instalar (en el servidor, 10 minutos)

1. Entra al servidor desde Terminal:

```bash
ssh ubuntu@TU_IP
```

   Ahora todo lo que escribas se ejecuta **en el servidor** (el texto de la izquierda cambia a `ubuntu@aitrader`).

2. Descomprime e instala (pega las tres líneas):

```bash
python3 -m zipfile -e ai-trader-main.zip .
cd ai-trader-main
sudo bash servidor/instalar.sh
```

3. El instalador trabaja solo unos minutos y te pregunta tres cosas:
   - **Usuario de la cuenta PAPER** de IBKR.
   - **Contraseña de la cuenta PAPER** (al escribirla no se ve nada; es normal).
   - **Número de cuenta paper**: pulsa Intro para usar `DUR933797`.

   Se guardan **solo en el servidor** (`servidor/.env` y `servidor/ib_password.txt`, que nadie más del servidor
   puede leer). Nunca van a GitHub.

4. Al final construye y arranca todo (la primera vez, 3-5 minutos).

---

## 6. Aprobar el inicio de sesión y comprobar que funciona

1. **Mira el móvil.** Si IBKR Mobile te pide aprobar un inicio de sesión, apruébalo. (Con cuentas paper muchas veces
   no lo pide.) Si no llegas a tiempo, el Gateway lo vuelve a intentar solo a los pocos minutos.
2. Mira el Gateway:

```bash
bot logs-gateway
```

   Espera a ver líneas que digan que el login ha terminado (*Login has completed* o parecido). Sal con **Ctrl + C**
   (solo dejas de mirar; el Gateway sigue).

3. Mira el motor:

```bash
bot logs
```

   Con los mercados cerrados verás `mercados cerrados, esperando`: es lo correcto. Con la bolsa abierta verás pasos
   con equity, ejecuciones y decisiones. Sal con **Ctrl + C**.

4. Resumen en cualquier momento:

```bash
bot estado
```

5. Ya puedes salir del servidor con `exit` y **apagar el Mac**: el bot sigue en la nube.

---

## Día a día

Para cualquier cosa: abre Terminal en el Mac, entra con `ssh ubuntu@TU_IP` y usa la orden `bot`:

| Quiero… | Escribo |
| --- | --- |
| Ver si todo va bien, dinero y posiciones | `bot estado` |
| Ver qué hace el motor en directo (salir: Ctrl+C) | `bot logs` |
| Ver el login de IB Gateway (salir: Ctrl+C) | `bot logs-gateway` |
| **Freno de emergencia** (no entra nada y cierra las posiciones del bot) | `bot kill-switch motivo del freno` |
| Quitar el freno | `bot reanudar Sebastian` |
| Parar el bot y el Gateway (no se borra nada) | `bot parar` |
| Volver a arrancarlos | `bot arrancar` |
| Reiniciarlos (p. ej. tras cambiar un ajuste) | `bot reiniciar` |
| Ver todas las órdenes | `bot ayuda` |
| Salir del servidor (el bot sigue) | `exit` |

**Si el servidor se reinicia** (mantenimiento de Oracle, actualizaciones, o si lo vuelves a iniciar), IB Gateway y el motor arrancan solos.

### Reinicio diario y doble factor (2FA)

- IB Gateway se reinicia **cada día a las 06:15** (hora de Madrid, con la bolsa de EE. UU. cerrada y antes de abrir
  Europa). Ese reinicio **no** pide aprobar nada en el móvil.
- **Una vez por semana** (normalmente el domingo) IBKR obliga a un inicio de sesión completo. Si te llega un aviso a
  IBKR Mobile, apruébalo. Si no lo apruebas, el Gateway lo reintenta solo cada pocos minutos.
- Mientras el Gateway no está conectado, el motor no puede operar: lo apunta en `bot logs` y sigue intentándolo.
  Los stops de las posiciones están en IBKR y siguen funcionando aunque el bot no esté conectado.

### Posiciones que ya tenías (las 1000 NVDA)

La plantilla ya viene con `IB_IGNORAR=NVDA`: el sistema **no toca ni cuenta** esas acciones (no entran en el capital
del bot y no las vende). Si quieres ignorar más símbolos, sepáralos con comas (`IB_IGNORAR=NVDA,AAPL`).
Necesita que el motor tenga la opción `--ignorar`; si tu versión aún no la tiene, `bot logs` muestra un aviso.

Si al arrancar el motor encuentra posiciones en IBKR que no cuadran con su libro, **se para y no se relanza en
bucle**: `bot logs` explica cuál es. Añade ese símbolo a `IB_IGNORAR` (o, si de verdad quieres que el bot las
gestione, `ADOPTAR_POSICIONES=si`) y luego `bot reiniciar`.

### Cambiar un ajuste

Los ajustes del servidor están en `servidor/.env`. Para editarlo:

```bash
sudo nano ~/ai-trader-main/servidor/.env
```

Cambia lo que quieras, guarda con **Ctrl + O**, Intro, sal con **Ctrl + X**, y aplica con `bot reiniciar`.

- Cambiar la contraseña de la paper: `sudo bash ~/ai-trader-main/servidor/instalar.sh` después de borrar el
  archivo viejo (`sudo rm ~/ai-trader-main/servidor/ib_password.txt`); te la vuelve a pedir.
- Universo de activos, capital, intervalo...: como en el Mac, en `config/live.yaml` (copia de
  `config/live.example.yaml`) dentro de `~/ai-trader-main/config/`. Después, `bot reiniciar`.

---

## Actualizar a una versión nueva

1. En el Mac: descarga otra vez el ZIP de GitHub (Code → Download ZIP) y súbelo igual que en el paso 4:

```bash
scp ~/Downloads/ai-trader-main.zip ubuntu@TU_IP:
```

   (Si el Mac lo guardó como `ai-trader-main (1).zip`, borra el viejo de *Descargas* antes o cambia el nombre.)

2. En el servidor:

```bash
bot actualizar
```

Tus datos (`servidor/.env`, la contraseña, el diario, el estado y las velas) no se tocan.

---

## Coste: comprobar que sigue en 0 €

- En la consola de Oracle: menú ☰ → **Billing & Cost Management** → **Cost analysis**: debe salir 0.
- Lo único que te podría costar dinero es pasar la cuenta a *Pay As You Go*. No lo hagas.
- Para dejarlo del todo: consola → *Compute* → *Instances* → `aitrader` → **Terminate** (marca también borrar el
  disco). Se borra todo lo que había dentro; si quieres guardar el diario y el estado antes:
  `scp -r ubuntu@TU_IP:ai-trader-main/engine_state ~/Downloads/`.

---

## Si algo va mal

| Lo que ves | Qué hacer |
| --- | --- |
| `ssh: connect to host ... Connection refused` o se queda colgado | Espera 2 minutos tras crear el servidor. Comprueba la IP y que el servidor está *Running*. |
| `Permission denied (publickey)` | Usa el usuario `ubuntu` (no `root`). Si sigue, la llave del paso 2 no se pegó: termina el servidor y créalo de nuevo pegando la llave. |
| El servidor aparece **Stopped** en Oracle | Lo paró Oracle por "ocioso" o por mantenimiento: pulsa **Start**. Todo arranca solo. |
| `bot logs-gateway` repite *login failed* o *invalid password* | Usuario o contraseña de la **paper** mal. Ver "Cambiar la contraseña de la paper" arriba. |
| `bot logs-gateway` dice que espera el 2FA | Aprueba en IBKR Mobile. Si no llega, abre la app y mira las notificaciones. |
| *existing session* / el Gateway se desconecta solo | Has entrado con el usuario paper en otro sitio (TWS en el Mac, web). Ciérralo. |
| `bot logs` repite `sin conexión con IBKR en ib-gateway:4004` | El Gateway aún no ha entrado (mira `bot logs-gateway`) o está en su reinicio diario. Se arregla solo. |
| `bot logs` dice que el motor queda PARADO | Lee el mensaje de encima: casi siempre es un descuadre de posiciones (ver "Posiciones que ya tenías"). Tras arreglarlo: `bot reiniciar`. |
| Falla la descarga de velas (Yahoo) | A veces Yahoo limita a los servidores de la nube. El motor lo apunta y lo reintenta en el siguiente paso; si pasa todos los días, avísanos. |

### Ver la pantalla del Gateway (solo para diagnosticar)

Pon una contraseña en `VNC_PASSWORD=` de `servidor/.env` y `bot reiniciar`. Desde el Mac:

```bash
ssh -L 5900:127.0.0.1:5900 ubuntu@TU_IP
```

y en Finder → *Ir* → *Conectarse al servidor* → `vnc://127.0.0.1:5900`. Al terminar, deja `VNC_PASSWORD=` vacío y
`bot reiniciar`. El VNC nunca queda abierto a internet.

---

## Seguridad, en resumen

- Al servidor solo se entra con la llave de tu Mac; el cortafuegos solo deja pasar SSH. Ningún puerto del bot ni del
  Gateway está abierto a internet.
- Usuario y contraseña de IBKR solo están en el servidor, en archivos que solo puede leer el administrador; el ZIP y
  GitHub no los llevan.
- Solo paper: modo fijado en `servidor/docker-compose.yml`, cuenta `DU…` obligatoria y puertos reales bloqueados en
  `execution/settings.py`.
- Ubuntu instala solo las actualizaciones de seguridad.

---

## Alternativa de pago (si Oracle no te da servidor)

**Hetzner Cloud CX23** (2 procesadores, 4 GB, Alemania): 5,49 € al mes + unos 0,50 € de IPv4 + IVA, unos **7,30 €
al mes**, cobrado por horas. Se crea en <https://console.hetzner.com> → *Add Server* → Ubuntu 24.04 → *Shared vCPU
x86* → **CX23** → pega tu llave SSH. Después, los pasos 4 a 6 son iguales cambiando `ubuntu@TU_IP` por
`root@TU_IP`. Ojo: en Hetzner un servidor apagado **sigue cobrando**; para dejar de pagar hay que borrarlo (*Delete*).
