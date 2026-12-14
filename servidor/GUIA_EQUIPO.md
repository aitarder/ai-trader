# Guía del modo equipo: Carlos y Sebastián sobre el mismo motor

**Qué consigues:** el motor corre en UN solo ordenador (el servidor de casa o el Mac de Sebastián) y los dos abrís
vuestra app y veis lo mismo: cuenta, diario, backtests... En la pantalla **Equipo** veis quién está conectado, qué ha
hecho cada uno (cambios de capital, kill-switch, backtests...) y dejáis notas.

**Cómo se conecta (sin abrir nada a internet):** con **Tailscale**, una red privada gratuita. Cada aparato recibe una
dirección que empieza por `100.` y solo vuestros aparatos pueden llegar a ella. Además cada uno tiene su **token**
(una contraseña larga) para que el motor sepa quién hace cada cosa.

```
 Tu app (Windows) ──┐
                    ├── red privada Tailscale ──► Servidor con el motor (python -m product_api --host 100.x.y.z)
 App de Sebas (Mac)─┘
```

> Si no configuras nada de esto, todo sigue funcionando como siempre (solo tu ordenador, dirección 127.0.0.1).

---

## Paso 1. Instalar Tailscale (en los tres sitios: servidor, Windows y Mac)

1. Entra en <https://tailscale.com/download> y descarga la versión de cada sistema.
   - **Windows:** ejecuta el instalador y sigue los pasos. Aparece un icono en la barra de tareas (abajo a la derecha).
   - **Mac:** instala la app (o desde la App Store). Aparece un icono en la barra de menú (arriba).
   - **Servidor Linux:** `curl -fsSL https://tailscale.com/install.sh | sh` y luego `sudo tailscale up`.
2. Abre Tailscale e **inicia sesión**. Importante: tenéis que estar **en la misma red de Tailscale**. Dos formas:
   - Lo más fácil: usad **la misma cuenta** (la misma cuenta de Google/Microsoft) en todos los aparatos.
   - O cada uno con su cuenta: quien tenga el servidor entra en <https://login.tailscale.com/admin/machines>, pulsa
     los tres puntos del servidor → **Share** y pone el correo del otro.
3. Comprueba que los tres aparecen en <https://login.tailscale.com/admin/machines> con un punto verde.

## Paso 2. Averiguar la dirección del servidor

En el ordenador donde corre el motor:

- **Windows (PowerShell):** `tailscale ip -4`
- **Mac / Linux (Terminal):** `tailscale ip -4`

Sale algo como `100.101.102.103`. Apúntala: es la **dirección del servidor**. (También se ve al hacer clic en el icono
de Tailscale.)

## Paso 3. Crear un token para cada uno

Un token es una cadena larga al azar. Crea uno **para Carlos** y otro **para Sebastián** (distintos).

- **Windows (PowerShell):**
  ```powershell
  -join ((48..57) + (97..122) | Get-Random -Count 32 | ForEach-Object { [char]$_ })
  ```
- **Mac / Linux (Terminal):**
  ```bash
  openssl rand -hex 16
  ```

Ejecútalo dos veces y guarda cada resultado. Cada persona debe conocer **solo el suyo** (se lo pasas por un mensaje
privado, no por un grupo grande ni por correo sin cifrar).

## Paso 4. Decirle al motor quién es quién

En la carpeta del proyecto, en el ordenador del motor, abre el archivo **`.env`** (si no existe, créalo; no se sube a
GitHub) y añade UNA línea con los dos usuarios:

```
TEAM_USERS=carlos:PEGA_AQUI_EL_TOKEN_DE_CARLOS,sebas:PEGA_AQUI_EL_TOKEN_DE_SEBAS
```

- Los nombres van en minúsculas, sin espacios. Sin comillas.
- Si prefieres un archivo de configuración: copia `config/equipo.example.yaml` a `config/equipo.yaml` y pon los tokens
  en el `.env` como `TEAM_TOKEN_CARLOS=...` y `TEAM_TOKEN_SEBAS=...` (el YAML nunca lleva tokens).
- El `API_TOKEN` antiguo, si lo tenías, sigue funcionando (entra como usuario `admin`).

## Paso 5. Arrancar el motor y la API abierta al equipo

En el ordenador del motor, con el motor ya arrancado como siempre, arranca la API con la dirección de Tailscale:

```
python -m product_api --host 100.101.102.103
```

(cambia la dirección por la tuya del paso 2). Verás `Modo equipo: escuchando en 100.101.102.103:8765`.

- Si dice **«No arranco en ...: sin tokens»**, es que falta el paso 4 (es una protección: sin tokens no se abre a nadie).
- **Windows:** la primera vez puede salir un aviso del Firewall: pulsa **Permitir** (red privada).
- Sin `--host`, la API sigue escuchando solo en 127.0.0.1 (solo ese ordenador), como siempre.

## Paso 6. Conectar cada app

En la app de cada uno: **Ajustes → Servidor del equipo**:

1. **URL del servidor:** `http://100.101.102.103:8765` (tu dirección del paso 2; con `http`, no `https`: Tailscale ya
   cifra todo).
2. **Usuario:** `carlos` (o `sebas`).
3. **Tu token:** el tuyo del paso 3.
4. Pulsa **Guardar y probar conexión**. Debe decir **«Conectado como carlos»**. Si el token es de otro usuario, te avisa.

Arriba a la derecha verás **«Conectado como carlos»** y las iniciales de quien esté conectado. La pantalla **Equipo**
(barra lateral) enseña quién está y qué ha hecho cada uno. Los botones **Nota** del Diario, Backtests y Estrategias
abren las notas de ese elemento.

**Alternativa sin instalar la app:** si en el servidor has hecho `npm run build` en `app/`, abre en cualquier
navegador `http://100.101.102.103:8765` y la app carga desde ahí (pide el token en Ajustes la primera vez).

## Desde la app (sin tocar archivos)

Alternativa a los pasos 3 y 4: crear el equipo e invitar desde la propia app. **Lo de arriba sigue funcionando igual**
(`TEAM_USERS` y el token de Ajustes); los usuarios creados desde la app se suman a esos.

1. **El primero crea el equipo.** Abre la app contra el servidor. Si el servidor aún no tiene ningún usuario, en
   *Equipo > Invitar* (o en la pantalla de acceso, pestaña «Crear equipo») pon el nombre del equipo y tu usuario.
   Serás el administrador y la app guarda tu token sola.
2. **Invitar.** En *Equipo > Invitar* pulsa «Generar código» y pásaselo a la otra persona (botón «Copiar»). Vale una
   sola vez y caduca a las 48 horas. Puedes revocarlo antes.
3. **Unirse.** La otra persona abre la app, elige «Unirme con código» en la pantalla de acceso, escribe el código y
   su usuario, y entra. Tras 5 códigos erróneos desde el mismo sitio hay que esperar 15 minutos.
4. **Quitar a alguien.** *Equipo > Miembros > Quitar acceso*. No puedes quitarte a ti mismo. Los usuarios definidos en
   el `.env` solo se quitan allí.

Dónde se guarda: `equipo/usuarios.json` e `invitaciones.json` dentro de la carpeta de datos (`AI_TRADER_HOME`, o la
carpeta del proyecto). Los tokens se guardan solo como hash: si alguien pierde el suyo, se le quita y se le invita
otra vez. Si el servidor tiene un `API_TOKEN`, hace falta ese token para crear el equipo la primera vez.

## Más fácil: que la app encuentre el servidor sola (S28)

En **Ajustes → Servidor del equipo** (o en el asistente del primer arranque, opción «equipo») pulsa **Buscar el bot en
Tailscale**. La app mira los aparatos encendidos de vuestra red de Tailscale y rellena la URL del que tenga el bot. Solo
te queda poner tu usuario y tu token. Si no encuentra ninguno, te dice qué falta (normalmente, arrancar la API con
`--host`).

## Avisos en el móvil (S28)

Operaciones, bloqueos de riesgo y errores del motor llegan al móvil aunque la app esté cerrada, con **ntfy** (gratis):

1. En el ordenador del motor, pon en el `.env` `NTFY_TEMA=` seguido de un nombre largo y secreto, por ejemplo
   `ai-trader-carlos-sebas-7f3k9q`. Reinicia la API.
2. En el móvil instala la app **ntfy** (App Store o Google Play) y suscríbete a ese mismo tema.
3. En **Ajustes → Preferencias → Avisos en el móvil**, pulsa **Probar**: debe llegar un aviso.

Quien sepa el nombre del tema puede leer los avisos (no llevan claves ni dinero, solo símbolo, cantidad, precio y
motivo), así que no lo compartáis.

## Si algo falla

| Síntoma | Qué mirar |
|---|---|
| «No se puede conectar con el motor» | ¿Tailscale está encendido en los dos aparatos? ¿La API está arrancada con `--host`? ¿La dirección es la del paso 2? Prueba en el navegador `http://100.x.y.z:8765/docs`. |
| «El token de la API no es correcto» | Copia el token otra vez, sin espacios. Debe ser el que pusiste en `TEAM_USERS` para tu nombre. |
| Conecta pero dice «es de otro usuario» | Estás usando el token del otro. |
| En Equipo no sale nadie conectado | Cada app avisa cada 30 s; espera medio minuto. Solo cuenta la ventana visible. |
| No se apunta la actividad | Solo se apunta con `TEAM_USERS` configurado. |

## Seguridad en tres líneas

- Nada se abre a internet: solo llegan los aparatos de vuestra red Tailscale.
- Cada token es una contraseña: no lo subas a GitHub ni lo pegues en capturas. Si se filtra, cámbialo en `.env` y
  reinicia la API.
- Para quitar el modo equipo: borra `TEAM_USERS` del `.env` y arranca la API sin `--host`.
