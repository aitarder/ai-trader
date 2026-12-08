# El bot en un ordenador viejo de casa (gratis, con el Mac apagado)

Un ordenador viejo que se queda encendido en casa hace de servidor: IB Gateway entra solo en IBKR **paper** y el motor
opera aunque tu Mac esté apagado. No pagas ningún servicio. Lo único que gasta es la luz (más abajo, cuánto).

Le vas a instalar **Ubuntu Server 24.04 LTS**: es gratis, no tiene escritorio (ocupa y gasta poco) y es el sistema
para el que están hechos los scripts de `servidor/`. Funciona igual que un servidor en la nube.

> **Se borra todo el disco de ese ordenador.** Si tiene fotos o documentos, cópialos antes.
>
> **¿Prefieres no borrar nada?** Si el ordenador tiene Windows, el bot puede funcionar dentro de Windows:
> [`GUIA_WINDOWS.md`](GUIA_WINDOWS.md).

Tiempo: 1 hora la primera vez.

---

## 0. ¿Sirve mi ordenador?

| | Mínimo | Recomendado |
| --- | --- | --- |
| Procesador | Intel o AMD de 64 bits (casi cualquiera de 2010 en adelante) | 2 núcleos o más |
| Memoria (RAM) | **4 GB** | 8 GB |
| Disco | 32 GB | 64 GB o más, mejor SSD |
| Red | Wi-Fi | **Cable de red** al router (más estable) |

- IB Gateway con IBC y el motor funcionan en Intel/AMD (la imagen de IB Gateway publica versión `amd64`).
- Con 4 GB funciona; con 2 GB no (solo IB Gateway ya usa 1-1,5 GB).
- **Portátil viejo:** vale y tiene una ventaja: la batería aguanta los cortes de luz cortos. Déjalo siempre enchufado.
  La tapa se puede cerrar (el instalador hace que no se duerma). Si la batería está hinchada, quítala.
- **Luz:** un portátil gasta 8-15 W (≈ 1-2 € al mes); un PC de sobremesa viejo, 25-50 W (≈ 4-8 € al mes).

### Si es una Microsoft Surface

- **Antes de nada, mira el procesador** (Windows → *Configuración* → *Sistema* → *Información* → *Procesador*):
  - **Intel Core** (i3, i5, i7, m3, Core Ultra) o **AMD Ryzen**: vale, sigue esta guía.
  - **Snapdragon** o **Microsoft SQ1/SQ2** (Surface Pro X, Pro 9 5G, Pro 11, Laptop 7 y otras ARM): Ubuntu Server
    no funciona bien en ellas. No sigas; dilo y se prepara otra vía.
  - RAM: con 4 GB vale justo; con 8 GB va sobrado.
- **Teclado:** el teclado de tapa (*Type Cover*) a veces no funciona durante la instalación. Ten a mano un
  **teclado USB** (y un adaptador USB-C si tu Surface no tiene USB normal).
- **Red:** la Surface no tiene puerto de cable. La Wi-Fi suele funcionar; si da problemas, un **adaptador USB a
  Ethernet** (unos 10-15 €) lo hace mucho más estable. Necesitas un **hub USB** si tienes que conectar a la vez
  el pendrive, el teclado y el adaptador.
- **Arrancar desde el USB** (en vez del paso 2): apágala del todo, mete el USB, **mantén pulsado el botón de bajar
  volumen** y pulsa encendido; suelta el volumen cuando salga el logo de Surface.
- **Secure Boot:** si no arranca desde el USB, entra en la configuración de la Surface (**mantén subir volumen** y
  pulsa encendido) → *Security* → *Secure Boot* → *Change configuration* → **Microsoft & 3rd party CA** →
  *Exit* → *Restart now*. Después repite lo de bajar volumen.
- **Cortes de luz:** la Surface no tiene la opción del paso 4. La batería aguanta los cortes normales; déjala
  siempre enchufada. Si un corte largo la agotara, al volver la luz hay que pulsar el botón de encendido.
- **Pantalla:** cuando todo funcione, puedes cerrar la tapa o apagar la pantalla: el instalador hace que no se
  duerma.

---

## 1. Crear el USB de instalación (en el Mac, 20 minutos)

Necesitas un pendrive de **8 GB o más** (se borra).

1. Descarga Ubuntu Server: <https://ubuntu.com/download/server> → **Download Ubuntu Server 24.04 LTS**. Es un archivo
   `ubuntu-24.04.x-live-server-amd64.iso` de unos 3 GB. (Aunque tu Mac sea M1/M2/M3, descarga este: es para el
   ordenador viejo, no para el Mac.)
2. Descarga e instala **balenaEtcher**: <https://etcher.balena.io> (versión para macOS; si tu Mac es M1/M2/M3,
   la de Apple Silicon / arm64).
3. Mete el pendrive en el Mac, abre balenaEtcher:
   - **Flash from file** → elige el `.iso` que descargaste.
   - **Select target** → elige el pendrive (fíjate en el tamaño para no equivocarte de disco).
   - **Flash!** → te pide la contraseña del Mac. Espera a que acabe y valide (5-10 minutos).
4. Si el Mac dice *"El disco no es legible"* al terminar: pulsa **Expulsar**. Es normal.

---

## 2. Arrancar el ordenador viejo desde el USB

1. Conecta el ordenador al router **con cable de red** (si puedes), mete el USB y enciéndelo.
2. Nada más encenderlo, pulsa repetidamente la tecla del **menú de arranque**. Depende de la marca:

   | Marca | Menú de arranque | Configuración (BIOS) |
   | --- | --- | --- |
   | HP | Esc y luego F9 | Esc y luego F10 |
   | Dell | F12 | F2 |
   | Lenovo | F12 (o el botón pequeño "Novo") | F1 o F2 |
   | Acer | F12 | F2 |
   | Asus | Esc o F8 | F2 o Supr |
   | Otros / PC montado | F12, F11 o Esc | Supr o F2 |

3. Elige el pendrive (puede llamarse *USB*, *UEFI: …* o la marca del pendrive).
4. Aparece un menú negro: elige **Try or Install Ubuntu Server**.

Si arranca Windows en vez del USB: reinicia y prueba otra tecla, o entra en la BIOS y pon el USB primero en
*Boot order*. Si dice algo de *Secure Boot*, Ubuntu lo admite; si aun así no arranca, desactiva *Secure Boot* en la
BIOS.

---

## 3. Instalar Ubuntu Server (20 minutos)

Se maneja con el teclado: **flechas** para moverte, **Espacio** para marcar, **Intro** para aceptar.

1. **Idioma:** *Español* (o English, da igual).
2. **Teclado:** *Spanish* / *Español*.
3. **Tipo de instalación:** *Ubuntu Server* (no el "minimized").
4. **Red:** con cable aparecerá una dirección tipo `192.168.1.45` → *Hecho*. Con Wi-Fi: elige la red Wi-Fi, pon
   la contraseña y espera a que salga la dirección.
5. **Proxy:** vacío. **Mirror (réplica):** el que viene → *Hecho*.
6. **Almacenamiento:** *Usar un disco entero* → el disco del ordenador → *Hecho* → *Continuar* (aquí se borra
   el disco).
7. **Perfil** (apúntalo):
   - Tu nombre: `Sebastian`
   - **Nombre del servidor:** `aitrader`
   - **Nombre de usuario:** `sebas`
   - **Contraseña:** una que recuerdes (la pedirá a veces con `sudo`).
8. **Ubuntu Pro:** *Saltar por ahora* → Continuar.
9. **SSH:** marca **Instalar servidor OpenSSH** (con Espacio). Esto es lo que te deja entrar desde el Mac. *Hecho*.
10. **Snaps destacados:** no marques ninguno → *Hecho*.
11. Espera a que termine. Cuando salga **Reiniciar ahora**, púlsalo y **quita el USB** cuando lo pida.
12. Al arrancar, escribe el usuario `sebas` y tu contraseña. Escribe:

```bash
hostname -I
```

   Apunta el primer número que sale (p. ej. `192.168.1.45`): es la dirección del ordenador en tu casa.

---

## 4. Que arranque solo después de un corte de luz (BIOS, 5 minutos)

Así, si se va la luz, al volver el ordenador se enciende solo y el bot vuelve a operar sin que hagas nada.

1. Reinicia el ordenador y pulsa la tecla de **Configuración (BIOS)** de la tabla del paso 2.
2. Busca una opción con un nombre parecido a estos (suele estar en *Power*, *Power Management*, *Advanced* o
   *Chipset*):
   - *Restore on AC Power Loss*, *AC Power Recovery*, *After Power Failure*, *AC Back*, *Power On after Power Fail*
3. Ponla en **Power On** (o *Always On*; *Last State* también vale).
4. Guarda y sal (casi siempre **F10** → *Yes*).

En muchos portátiles esa opción no existe: no pasa nada, la batería aguanta los cortes cortos. Si se agotara, al
volver la luz hay que pulsar el botón de encendido.

---

## 5. Instalar el bot (desde el Mac, 15 minutos)

Ya puedes desenchufar la pantalla y el teclado del ordenador viejo: a partir de aquí todo se hace desde el Mac, en
la misma red de casa. Cambia `192.168.1.45` por la dirección que apuntaste.

1. Antes, lee el apartado **"1. Antes de empezar"** de [`GUIA_SERVIDOR.md`](GUIA_SERVIDOR.md) (usuario de la cuenta
   paper y IBKR Mobile).
2. En GitHub: botón verde **Code** → **Download ZIP** (se guarda en *Descargas* como `ai-trader-main.zip`).
3. En el **Terminal** del Mac, súbelo al ordenador viejo:

```bash
scp ~/Downloads/ai-trader-main.zip sebas@192.168.1.45:
```

   La primera vez pregunta *"Are you sure…?"*: escribe `yes`. Luego pide la contraseña de `sebas`.

4. Entra al ordenador viejo e instala:

```bash
ssh sebas@192.168.1.45
```

```bash
python3 -m zipfile -e ai-trader-main.zip .
cd ai-trader-main
sudo bash servidor/instalar.sh
```

   Pide tu contraseña de `sebas` (por el `sudo`) y luego el usuario, la contraseña y la cuenta de la **paper**,
   como explica el paso 5 de [`GUIA_SERVIDOR.md`](GUIA_SERVIDOR.md). Además, en un ordenador de casa el instalador:
   - hace que **no se suspenda nunca** (tampoco al cerrar la tapa de un portátil),
   - le da el nombre **`aitrader.local`** en tu red, para no depender de la dirección numérica.

5. Si te llega un aviso a **IBKR Mobile**, apruébalo. Comprueba con `bot logs-gateway`, `bot logs` y `bot estado`
   (paso 6 de [`GUIA_SERVIDOR.md`](GUIA_SERVIDOR.md)).

**A partir de ahora** entras con:

```bash
ssh sebas@aitrader.local
```

Y todo lo demás (día a día, kill-switch, cambiar ajustes, actualizar, problemas) es igual que en
[`GUIA_SERVIDOR.md`](GUIA_SERVIDOR.md), cambiando `ubuntu@TU_IP` por `sebas@aitrader.local`.

---

## Opcional: entrar sin contraseña

En el Mac (si ya creaste una llave con `ssh-keygen`; si no, créala como en el paso 2 de `GUIA_SERVIDOR.md`):

```bash
ssh-copy-id sebas@aitrader.local
```

---

## Si algo va mal (específico del ordenador de casa)

| Lo que ves | Qué hacer |
| --- | --- |
| `ssh: Could not resolve hostname aitrader.local` | Usa la dirección numérica (`hostname -I` en el ordenador viejo). Comprueba que el Mac está en la misma Wi-Fi. |
| `Connection refused` al hacer ssh | No se marcó *Instalar servidor OpenSSH*. En el ordenador viejo: `sudo apt install -y openssh-server`. |
| No arranca desde el USB | Prueba otra tecla del paso 2 u otro puerto USB; vuelve a crear el USB con balenaEtcher. |
| Durante la instalación no aparece la Wi-Fi | Usa cable de red. Algunas tarjetas Wi-Fi viejas no tienen controlador en Ubuntu Server. |
| Tras un corte de luz no ha vuelto | Enciéndelo con el botón y revisa la opción de la BIOS (paso 4). El bot arranca solo al encender. |
| Se cortó internet en casa | No hagas nada: IB Gateway y el motor se reconectan solos cuando vuelve. Los stops están en IBKR. |

Fuera de casa no puedes entrar al ordenador (no hace falta: el bot funciona solo). Si algún día lo necesitas, se
puede añadir Tailscale (gratis) para entrar desde cualquier sitio; pídelo y se prepara.
