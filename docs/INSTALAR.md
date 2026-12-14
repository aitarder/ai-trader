# Instalar AI Trader (Windows, Mac y Linux)

Un solo archivo por sistema, con el motor y la API dentro: no hace falta Python ni comandos. Al abrir la app, el
servidor local arranca solo y te lleva a la pantalla principal.

**Página de descargas fija (siempre la última versión de `main`):**
https://github.com/aitarder/ai-trader/releases/tag/app-ultima

Enlaces directos (no cambian entre versiones):

| Sistema | Archivo |
|---|---|
| Windows | https://github.com/aitarder/ai-trader/releases/download/app-ultima/AI-Trader-Windows.exe |
| Mac con chip Apple (M1, M2, M3, M4) | https://github.com/aitarder/ai-trader/releases/download/app-ultima/AI-Trader-Mac-AppleSilicon.dmg |
| Mac con Intel | https://github.com/aitarder/ai-trader/releases/download/app-ultima/AI-Trader-Mac-Intel.dmg |
| Linux (cualquier distro) | https://github.com/aitarder/ai-trader/releases/download/app-ultima/AI-Trader-Linux.AppImage |
| Linux Debian / Ubuntu | https://github.com/aitarder/ai-trader/releases/download/app-ultima/AI-Trader-Linux.deb |

> Mientras el repositorio sea **privado**, estos enlaces solo funcionan con la sesión de GitHub iniciada en el
> navegador (cuenta con acceso al repo). Además, las actualizaciones automáticas **no pueden** descargarse de un repo
> privado (la app no lleva ningún token): hay que hacer el repo público o publicar las Releases en otro sitio.

## Windows
1. Descarga `AI-Trader-Windows.exe` y ábrelo. Se instala solo para tu usuario (sin permisos de administrador).
2. Si sale **"Windows protegió su PC"** (SmartScreen): es porque el instalador aún no lleva firma de pago. Pulsa
   **Más información** y luego **Ejecutar de todas formas**.
3. Abre AI Trader desde el menú Inicio.

## Mac
1. Mira tu chip: menú Apple -> **Acerca de este Mac**. "Apple M..." = Apple Silicon; "Intel" = Intel.
2. Descarga el `.dmg` que toca, ábrelo y arrastra **AI Trader** a Aplicaciones.
3. La primera vez, macOS puede decir que no puede verificar al desarrollador (o que "está dañada"). Es por la falta
   de firma de Apple. Solución, a elegir:
   - Clic derecho (o Control + clic) sobre AI Trader en Aplicaciones -> **Abrir** -> **Abrir**.
   - O en Ajustes del Sistema -> Privacidad y seguridad -> **Abrir igualmente**.
   - O en Terminal: `xattr -dr com.apple.quarantine "/Applications/AI Trader.app"`.

## Linux
- **AppImage** (cualquier distro): descárgalo, `chmod +x AI-Trader-Linux.AppImage` (o clic derecho -> Propiedades ->
  Permitir ejecutar) y ábrelo con doble clic. Si pide FUSE: `sudo apt install libfuse2`.
- **.deb** (Debian, Ubuntu, Mint): `sudo apt install ./AI-Trader-Linux.deb` (o doble clic en el instalador de
  software). Necesita Ubuntu 22.04 o más nuevo.
- Las claves se guardan en el llavero del sistema (necesita GNOME Keyring o KWallet); si no hay, van a `.env`.

## Actualizaciones automáticas
Al abrirse, la app busca `latest.json` en la Release `app-ultima`. Si hay versión nueva con **firma válida**, la
descarga, para el servidor local, se instala y se reinicia sola (tarda unos segundos, justo al abrir). Si falla algo
(sin internet, sin firma), no pasa nada: sigue la versión actual. Para desactivarlo: variable de entorno
`AI_TRADER_SIN_ACTUALIZAR=1`.

### Activar las actualizaciones (se hace una sola vez)
Hasta que se haga, los instaladores se construyen **sin firmar** y la app no se actualiza sola (el workflow lo avisa).

1. Genera la clave (en PowerShell, dentro de la carpeta `app`):
   ```
   npm ci
   npx tauri signer generate --ci -w "$HOME\.tauri\ai-trader.key"
   ```
   Crea dos archivos: `ai-trader.key` (**privada**, nunca al repo ni a nadie) y `ai-trader.key.pub` (pública).
   Con `--ci` no lleva contraseña. Si prefieres contraseña, quita `--ci` y guárdala como secreto
   `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`.
2. Copia el contenido de `ai-trader.key.pub` en `app/src-tauri/tauri.conf.json`, en `plugins.updater.pubkey`.
3. Guarda la privada como secreto de GitHub (repo -> Settings -> Secrets and variables -> Actions -> New secret)
   con nombre `TAURI_SIGNING_PRIVATE_KEY` y como valor el contenido de `ai-trader.key`. O con `gh`:
   `Get-Content "$HOME\.tauri\ai-trader.key" -Raw | gh secret set TAURI_SIGNING_PRIVATE_KEY`
4. Haz Merge a `main` (o lanza el workflow): ya firma y publica `latest.json`.

Guarda una copia de la clave privada en un sitio seguro: si se pierde, las apps ya instaladas no podrán
actualizarse y habrá que reinstalar a mano.

## Cómo se publican (para quien mantiene el repo)
Workflow `.github/workflows/app-instaladores.yml`: se lanza con cada push a `main` y a mano (Actions -> "Instaladores de
la app" -> Run workflow). Desde `main` reemplaza los archivos de la Release `app-ultima` y sube `latest.json`; desde
cualquier otra rama solo deja los instaladores como *artifacts* del run. Cada sistema se construye por separado: si
uno falla, los demás siguen.
