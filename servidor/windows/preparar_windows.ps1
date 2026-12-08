# Prepara un ordenador con Windows (sin borrar nada) para que AI Trader opere en IBKR PAPER siempre encendido:
# IB Gateway con IBC (entra solo y se reinicia cada día) + el motor, los dos al iniciar sesión, y sin reposo.
# Se lanza con doble clic en servidor\windows\Preparar_servidor_Windows.bat. Se puede repetir sin miedo.
# Guía: servidor\GUIA_WINDOWS.md. Solo paper: puerto 4002 y cuenta DU...; los puertos reales están bloqueados en
# execution\settings.py.

$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$IbcDir = Join-Path $env:LOCALAPPDATA 'IBC'
$IbcConfigDir = $IbcDir   # fuera de Documentos: OneDrive no se lleva la contraseña a la nube
$IbcConfig = Join-Path $IbcConfigDir 'config-aitrader.ini'
$EnvFile = Join-Path $Repo '.env'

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

# --- 1. Python y el programa --------------------------------------------------------------------------------
Paso '1/6 Python y AI Trader'
$Py = Join-Path $Repo '.venv\Scripts\python.exe'
if (-not (Test-Path $Py)) {
    Write-Host 'Instalando AI Trader. La primera vez tarda unos minutos...'
    # Preferimos Python 3.12 (todas las librerías tienen versión para él). Con el nuevo "Python Install Manager"
    # el lanzador py puede elegir una versión más nueva por defecto, así que se le pide la 3.12 expresamente.
    $py312 = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $antes = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { & py -3.12 -c "import sys" 2>&1 | Out-Null; $py312 = ($LASTEXITCODE -eq 0) } catch { $py312 = $false }
        $ErrorActionPreference = $antes
    }
    if ($py312) {
        & py -3.12 (Join-Path $Repo 'tools\instalar.py')
    } else {
        & cmd /c "`"$Repo\Instalar.bat`" < nul"
    }
    if (-not (Test-Path $Py)) {
        Parar ('No se pudo crear .venv. Instala Python 3.12 (con el Python Install Manager: abre PowerShell y escribe ' +
            'py install 3.12) y repite.')
    }
} else { Write-Host 'Ya instalado.' }

# --- 2. IB Gateway ------------------------------------------------------------------------------------------
Paso '2/6 IB Gateway'
$gw = Get-ChildItem -Path 'C:\Jts\ibgateway' -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match '^\d+$' } | Sort-Object { [int]$_.Name } -Descending | Select-Object -First 1
if ($null -eq $gw) {
    Parar ('No encuentro IB Gateway en C:\Jts\ibgateway. Instala "IB Gateway Stable" para Windows desde la web de ' +
        'IBKR (guía, paso 2) y vuelve a ejecutar esto.')
}
$GwVersion = $gw.Name
Write-Host "IB Gateway encontrado (versión $GwVersion)."

# --- 3. IBC (entra solo en IB Gateway) ----------------------------------------------------------------------
Paso '3/6 IBC (inicio de sesión automático)'
if (-not (Test-Path (Join-Path $IbcDir 'StartGateway.bat'))) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/IbcAlpha/IBC/releases/latest' -UseBasicParsing
    $asset = $release.assets | Where-Object { $_.name -like 'IBCWin*.zip' } | Select-Object -First 1
    if ($null -eq $asset) { Parar 'No encuentro la descarga de IBC para Windows en GitHub. Inténtalo más tarde.' }
    $zip = Join-Path $env:TEMP $asset.name
    Write-Host "Descargando $($asset.name) ($($release.tag_name))..."
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $zip -UseBasicParsing
    New-Item -ItemType Directory -Force -Path $IbcDir | Out-Null
    Expand-Archive -LiteralPath $zip -DestinationPath $IbcDir -Force
    Remove-Item -LiteralPath $zip -Force
} else { Write-Host 'IBC ya estaba descargado.' }

# StartGateway.bat: versión de Gateway, paper, reintento del 2FA y carpetas.
$start = Join-Path $IbcDir 'StartGateway.bat'
$bat = Get-Content -LiteralPath $start
$bat = $bat -replace '^set TWS_MAJOR_VRSN=.*', "set TWS_MAJOR_VRSN=$GwVersion"
$bat = $bat -replace '^set TRADING_MODE=.*', 'set TRADING_MODE=paper'
$bat = $bat -replace '^set TWOFA_TIMEOUT_ACTION=.*', 'set TWOFA_TIMEOUT_ACTION=restart'
$bat = $bat -replace '^set IBC_PATH=.*', "set IBC_PATH=$IbcDir"
$bat = $bat -replace '^set TWS_PATH=.*', 'set TWS_PATH=C:\Jts'
$bat = $bat -replace '^set CONFIG=.*', "set CONFIG=$IbcConfig"
Set-Content -LiteralPath $start -Value $bat -Encoding Ascii

# --- 4. Tus datos de IBKR PAPER -----------------------------------------------------------------------------
Paso '4/6 Tus datos de IBKR PAPER (se quedan solo en este ordenador)'
$tieneDatos = (Test-Path $IbcConfig) -and ((Get-Content -LiteralPath $IbcConfig) -match '^IbLoginId=.+$') -and
    -not ((Get-Content -LiteralPath $IbcConfig) -match '^IbLoginId=edemo$')
if ($tieneDatos) {
    Write-Host "Ya están guardados en $IbcConfig (para cambiarlos, borra ese archivo y repite)."
    $cuenta = ((Get-Content -LiteralPath $EnvFile -ErrorAction SilentlyContinue) -match '^IBKR_ACCOUNT=' |
        Select-Object -First 1) -replace '^IBKR_ACCOUNT=', '' -replace '\s*#.*$', ''
    if ($cuenta -notmatch '^(DU|DF)') { $cuenta = 'DUR933797' }
} else {
    $usuario = Read-Host 'Usuario de la cuenta PAPER de IBKR'
    $seguro = Read-Host 'Contraseña de la cuenta PAPER (no se ve al escribir)' -AsSecureString
    $clave = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
        [Runtime.InteropServices.Marshal]::SecureStringToBSTR($seguro))
    $cuenta = Read-Host 'Número de cuenta paper [DUR933797]'
    if ([string]::IsNullOrWhiteSpace($cuenta)) { $cuenta = 'DUR933797' }
    if ($cuenta -notmatch '^(DU|DF)') { Parar 'La cuenta debe empezar por DU (paper). Repite el preparador.' }

    New-Item -ItemType Directory -Force -Path $IbcConfigDir | Out-Null
    Copy-Item -LiteralPath (Join-Path $IbcDir 'config.ini') -Destination $IbcConfig -Force
    $ajustes = [ordered]@{
        'IbLoginId' = $usuario
        'IbPassword' = $clave
        'TradingMode' = 'paper'                       # FIJO: nunca la cuenta real
        'OverrideTwsApiPort' = '4002'                 # puerto paper de IB Gateway
        'ReadOnlyApi' = 'no'                          # el motor manda órdenes (en paper)
        'AcceptIncomingConnectionAction' = 'accept'   # el motor se conecta desde este mismo ordenador
        'ExistingSessionDetectedAction' = 'primary'
        'ReloginAfterSecondFactorAuthenticationTimeout' = 'yes'
        'AutoRestartTime' = '06:15 AM'                # reinicio diario sin pedir 2FA
        'AcceptNonBrokerageAccountWarning' = 'yes'
    }
    foreach ($k in $ajustes.Keys) {
        $lineas = Get-Content -LiteralPath $IbcConfig
        $lineas = $lineas | ForEach-Object { if ($_ -match "^$k=") { "$k=$($ajustes[$k])" } else { $_ } }
        Set-Content -LiteralPath $IbcConfig -Value $lineas -Encoding Ascii
    }
    # Solo tu usuario de Windows puede leer el archivo con la contraseña.
    & icacls $IbcConfig /inheritance:r /grant:r "$($env:USERNAME):F" | Out-Null
    $clave = $null
}

# .env del motor: IB Gateway paper en este ordenador, cuenta paper y las NVDA previas fuera del sistema.
if (-not (Test-Path $EnvFile)) { Copy-Item -LiteralPath (Join-Path $Repo '.env.example') -Destination $EnvFile }
Fijar-Clave $EnvFile 'IBKR_HOST' '127.0.0.1'
Fijar-Clave $EnvFile 'IBKR_PORT' '4002'
Fijar-Clave $EnvFile 'IBKR_ACCOUNT' $cuenta
$ignorar = ((Get-Content -LiteralPath $EnvFile) -match '^IBKR_IGNORAR=' | Select-Object -First 1) -replace '^IBKR_IGNORAR=', '' -replace '\s*#.*$', ''
if ([string]::IsNullOrWhiteSpace($ignorar)) { Fijar-Clave $EnvFile 'IBKR_IGNORAR' 'NVDA' }
Write-Host "Motor configurado: IB Gateway 127.0.0.1:4002, cuenta $cuenta."

# --- 5. Que no se duerma nunca enchufado -------------------------------------------------------------------
Paso '5/6 Sin reposo mientras está enchufado (la pantalla sí se apaga)'
& powercfg /change standby-timeout-ac 0
& powercfg /change hibernate-timeout-ac 0
& powercfg /change monitor-timeout-ac 5
# Cerrar la tapa enchufado = no hacer nada (SUB_BUTTONS / LIDACTION).
& powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0 2>$null
& powercfg /setactive SCHEME_CURRENT
Write-Host 'Hecho.'

# --- 6. Arranque automático al iniciar sesión --------------------------------------------------------------
Paso '6/6 Arranque automático (Programador de tareas)'
$ajustesTarea = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable -MultipleInstances IgnoreNew
$quien = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$alEntrar = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"

$gateway = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$start`" /INLINE" -WorkingDirectory $IbcDir
Register-ScheduledTask -TaskName 'AI Trader - IB Gateway' -Action $gateway -Trigger $alEntrar -Principal $quien `
    -Settings $ajustesTarea -Description 'IB Gateway paper con IBC (AI Trader)' -Force | Out-Null

$motorBat = Join-Path $Repo 'servidor\windows\motor.bat'
$motor = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$motorBat`"" -WorkingDirectory $Repo
Register-ScheduledTask -TaskName 'AI Trader - Motor' -Action $motor -Trigger $alEntrar -Principal $quien `
    -Settings $ajustesTarea -Description 'Motor de AI Trader en IBKR paper' -Force | Out-Null
Write-Host 'Tareas "AI Trader - IB Gateway" y "AI Trader - Motor" creadas.'

Write-Host ''
Write-Host '=====================================================================' -ForegroundColor Green
Write-Host ' Listo. Arrancando IB Gateway y el motor ahora mismo.' -ForegroundColor Green
Write-Host ' MIRA EL MOVIL: si IBKR Mobile pide aprobar el inicio de sesión, apruébalo.' -ForegroundColor Green
Write-Host ' Falta un paso a mano: el inicio de sesión automático de Windows (guía, paso 4).' -ForegroundColor Green
Write-Host ' Lo que hace el motor: engine_state\motor.log' -ForegroundColor Green
Write-Host '=====================================================================' -ForegroundColor Green
Start-ScheduledTask -TaskName 'AI Trader - IB Gateway'
Start-ScheduledTask -TaskName 'AI Trader - Motor'
Read-Host 'Pulsa Intro para cerrar'
