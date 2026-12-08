# Deja el panel de AI Trader siempre encendido en este Windows y visible SOLO desde tus aparatos (Mac, móvil) por
# Tailscale, con contraseña (token). No para ni toca el motor ni IB Gateway: añade una tarea más, "AI Trader - Panel".
# Se lanza con doble clic en servidor\windows\Preparar_panel_remoto.bat. Se puede repetir sin miedo (conserva el token).
# Guía: servidor\GUIA_WINDOWS.md, "Ver el panel desde el Mac y el móvil".

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$EnvFile = Join-Path $Repo '.env'
$Py = Join-Path $Repo '.venv\Scripts\python.exe'
$Tailscale = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
$Puerto = 8765

function Paso($texto) { Write-Host ''; Write-Host "==> $texto" -ForegroundColor Cyan }
function Parar($texto) {
    Write-Host ''; Write-Host $texto -ForegroundColor Red
    Read-Host 'Pulsa Intro para cerrar'; exit 1
}

# Escribe (o cambia) una clave KEY=valor en un archivo de texto, sin tocar el resto.
function Fijar-Clave([string]$archivo, [string]$clave, [string]$valor) {
    $lineas = @()
    if (Test-Path $archivo) { $lineas = @(Get-Content -LiteralPath $archivo -Encoding UTF8) }
    $hecho = $false
    for ($i = 0; $i -lt $lineas.Count; $i++) {
        if ($lineas[$i] -match "^\s*$([regex]::Escape($clave))\s*=") {
            $lineas[$i] = "$clave=$valor"; $hecho = $true
        }
    }
    if (-not $hecho) { $lineas += "$clave=$valor" }
    [System.IO.File]::WriteAllLines($archivo, [string[]]$lineas, (New-Object System.Text.UTF8Encoding($false)))
}

function Leer-Clave([string]$archivo, [string]$clave) {
    if (-not (Test-Path $archivo)) { return '' }
    $linea = (Get-Content -LiteralPath $archivo -Encoding UTF8) -match "^\s*$([regex]::Escape($clave))\s*=" |
        Select-Object -Last 1
    if (-not $linea) { return '' }
    return (($linea -replace "^\s*$([regex]::Escape($clave))\s*=", '') -replace '\s+#.*$', '').Trim()
}

function Nuevo-Token {
    $bytes = New-Object byte[] 16
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return (($bytes | ForEach-Object { $_.ToString('x2') }) -join '')
}

if (-not (Test-Path $Py)) { Parar 'Falta AI Trader instalado: ejecuta antes Preparar_servidor_Windows.bat.' }

# --- 1. Tailscale --------------------------------------------------------------------------------------------
Paso '1/4 Tailscale (la red privada entre tus aparatos)'
if (-not (Test-Path $Tailscale)) {
    Parar ("No encuentro Tailscale. Instálalo desde https://tailscale.com/download/windows, inicia sesión " +
        "(con la misma cuenta que usarás en el Mac y el móvil) y vuelve a hacer doble clic aquí.")
}
$ip = ''
try { $ip = (& $Tailscale ip -4 2>$null | Select-Object -First 1) } catch { $ip = '' }
if (-not $ip) {
    Parar ("Tailscale está instalado pero sin sesión: haz clic en su icono (abajo a la derecha, junto al reloj) " +
        "-> Log in, entra con tu cuenta y vuelve a hacer doble clic aquí.")
}
$ip = "$ip".Trim()
Write-Host "Dirección de este ordenador en Tailscale: $ip"

# --- 2. Usuario y token -----------------------------------------------------------------------------------------
Paso '2/4 Tu contraseña del panel (token)'
if (-not (Test-Path $EnvFile)) { Copy-Item -LiteralPath (Join-Path $Repo '.env.example') -Destination $EnvFile }
$usuario = (Read-Host 'Tu nombre para el panel, en minúsculas (Intro = sebas)').Trim().ToLower()
if (-not $usuario) { $usuario = 'sebas' }
if ($usuario -notmatch '^[a-z0-9_-]+$') { Parar "Nombre no válido: solo letras minúsculas, números, - y _." }
$equipo = Leer-Clave $EnvFile 'TEAM_USERS'
$pares = @()
if ($equipo) { $pares = @($equipo -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
$token = ''
foreach ($p in $pares) {
    $partes = $p -split ':', 2
    if ($partes.Count -eq 2 -and $partes[0].Trim() -eq $usuario) { $token = $partes[1].Trim() }
}
if ($token) {
    Write-Host "Ya tenías token para '$usuario': se conserva (tus aparatos siguen conectados)."
} else {
    $token = Nuevo-Token
    $pares += "${usuario}:$token"
    Fijar-Clave $EnvFile 'TEAM_USERS' ($pares -join ',')
    Write-Host "Token nuevo para '$usuario' guardado en .env (TEAM_USERS)."
}

# --- 3. Firewall: solo desde la red de Tailscale -----------------------------------------------------------
Paso '3/4 Permiso en el Firewall de Windows (pide permiso de administrador: pulsa Sí)'
$regla = "Remove-NetFirewallRule -DisplayName 'AI Trader - Panel' -ErrorAction SilentlyContinue; " +
    "New-NetFirewallRule -DisplayName 'AI Trader - Panel' -Direction Inbound -Protocol TCP -LocalPort $Puerto " +
    "-RemoteAddress 100.64.0.0/10 -Action Allow -Profile Any | Out-Null"
try {
    Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile', '-Command', $regla
    Write-Host "Permitido el puerto $Puerto solo desde tus aparatos de Tailscale (100.x)."
} catch {
    Write-Host 'No se dio el permiso de administrador. Si luego el Mac no conecta, repite este paso y pulsa Sí.' -ForegroundColor Yellow
}

# --- 4. Tarea que lo deja siempre encendido -----------------------------------------------------------------
Paso '4/4 Arranque automático (tarea "AI Trader - Panel")'
# Si ya había un panel abierto a Tailscale, se cierra para que arranque con el token nuevo (el motor no se toca).
Stop-ScheduledTask -TaskName 'AI Trader - Panel' -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -match 'product_api' -and $_.CommandLine -match '--host' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

$ajustesTarea = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable -MultipleInstances IgnoreNew
$quien = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$alEntrar = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$panelBat = Join-Path $Repo 'servidor\windows\panel.bat'
$panel = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$panelBat`"" -WorkingDirectory $Repo
Register-ScheduledTask -TaskName 'AI Trader - Panel' -Action $panel -Trigger $alEntrar -Principal $quien `
    -Settings $ajustesTarea -Description 'Panel de AI Trader visible desde tus aparatos por Tailscale' -Force | Out-Null
Start-ScheduledTask -TaskName 'AI Trader - Panel'

$url = "http://${ip}:$Puerto"
try { Set-Clipboard -Value $token } catch { }
Write-Host ''
Write-Host '=====================================================================' -ForegroundColor Green
Write-Host ' Listo. El panel queda siempre encendido en:' -ForegroundColor Green
Write-Host "     $url" -ForegroundColor Green
Write-Host "   Usuario: $usuario" -ForegroundColor Green
Write-Host "   Token:   $token   (ya está copiado: Ctrl+V para pegarlo)" -ForegroundColor Green
Write-Host ' En el Mac o el móvil (con Tailscale y la misma cuenta): abre esa dirección en Safari,' -ForegroundColor Green
Write-Host ' ve a Ajustes -> Servidor del equipo, pon usuario y token y pulsa "Guardar y probar".' -ForegroundColor Green
Write-Host ' Guarda el token en un sitio privado: es la contraseña del panel.' -ForegroundColor Green
Write-Host ' Lo que hace el panel: engine_state\panel.log' -ForegroundColor Green
Write-Host '=====================================================================' -ForegroundColor Green
Read-Host 'Pulsa Intro para cerrar'
