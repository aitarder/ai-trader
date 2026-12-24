//! Envoltorio de escritorio de AI Trader. Abre la ventana con la interfaz (React) y da notificaciones nativas.
//! No habla con el broker ni guarda claves: la interfaz se conecta a la API local del motor.
//!
//! S22: si el instalador lleva dentro el servidor (`servidor-app`, sidecar de Tauri hecho con PyInstaller),
//! la app lo arranca al abrirse, espera a que la API responda en 127.0.0.1:8765, recarga la ventana y lo cierra
//! al salir. Reglas (lo más simple):
//! - Si ya hay algo respondiendo en 127.0.0.1:8765 (p. ej. `Arrancar.bat`), no arranca otro: usa ese.
//!   Si el puerto está ocupado pero NO contesta por HTTP (un `servidor-app` colgado de una sesión anterior), lo
//!   cierra y arranca el suyo (pasó en la Surface con la 0.3.3: la app se quedaba con un servidor mudo).
//! - Si la variable de entorno `AI_TRADER_SIN_SERVIDOR_LOCAL=1` está definida (quien use un servidor remoto en
//!   Ajustes y no quiera nada local), no lo arranca.
//! - Si el instalador no lleva el servidor (compilación local sin `tauri.sidecar.conf.json`), sigue como antes.
//! - Si el servidor se cae solo, lo vuelve a arrancar (`servidor_caido`): es quien vigila el motor e IB Gateway y manda
//!   los avisos al móvil, y sin él nadie se enteraba.
//!
//! S25: actualizaciones firmadas (plugin updater de Tauri). Al abrir la app y cada 30 min: busca `latest.json` en la Release
//! fija `app-ultima`, comprueba la firma con la clave pública de `tauri.conf.json` (`plugins.updater.pubkey`), la
//! instala (cerrando antes servidor y motor) y reinicia. Si esa clave está vacía (aún no se ha generado) o `AI_TRADER_SIN_ACTUALIZAR=1`, no hace nada.

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{Manager, RunEvent, WindowEvent};
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;
use tauri_plugin_updater::UpdaterExt;

const PUERTO_API: u16 = 8765;
const ESPERA_MAXIMA: Duration = Duration::from_secs(120);

/// El proceso del servidor local (si lo hemos arrancado nosotros).
struct Servidor(Mutex<Option<CommandChild>>);

/// En marcha este rato = arrancó bien: la siguiente caída no cuenta como «seguida».
const SERVIDOR_ESTABLE: Duration = Duration::from_secs(10 * 60);
/// Caídas seguidas del servidor (ver `espera_relanzar`).
static CAIDAS: AtomicU32 = AtomicU32::new(0);
/// Se está instalando una versión nueva: nada de arrancar servidores, que el instalador no podría sustituir el archivo.
static ACTUALIZANDO: AtomicBool = AtomicBool::new(false);

/// Espera antes de volver a arrancar un servidor que lleva `seguidas` caídas seguidas: 5 s, 10 s, 20 s… hasta 10 min.
fn espera_relanzar(seguidas: u32) -> Duration {
    let segundos = 5u64 << seguidas.saturating_sub(1).min(10);
    Duration::from_secs(segundos.min(600))
}

fn api_responde() -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], PUERTO_API));
    TcpStream::connect_timeout(&addr, Duration::from_millis(400)).is_ok()
}

/// ¿Contesta de verdad por HTTP (no basta con que el puerto esté abierto)? Cualquier respuesta HTTP vale (401 incluido).
fn api_sana() -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], PUERTO_API));
    let Ok(mut s) = TcpStream::connect_timeout(&addr, Duration::from_millis(800)) else {
        return false;
    };
    let _ = s.set_read_timeout(Some(Duration::from_secs(4)));
    let _ = s.set_write_timeout(Some(Duration::from_secs(2)));
    if s.write_all(b"GET /estado HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        .is_err()
    {
        return false;
    }
    let mut buf = [0u8; 12];
    matches!(s.read(&mut buf), Ok(n) if n >= 5 && buf.starts_with(b"HTTP/"))
}

/// Cierra todos los `servidor-app` (uno huérfano de una sesión anterior, o el servidor y su motor antes de actualizar).
fn cerrar_servidor_huerfano() {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = std::process::Command::new("taskkill")
            .args(["/F", "/T", "/IM", "servidor-app.exe"])
            .creation_flags(0x0800_0000) // CREATE_NO_WINDOW
            .output();
    }
    #[cfg(not(windows))]
    {
        let _ = std::process::Command::new("pkill")
            .args(["-f", "servidor-app"])
            .output();
    }
    let inicio = Instant::now();
    while api_responde() && inicio.elapsed() < Duration::from_secs(10) {
        std::thread::sleep(Duration::from_millis(300));
    }
}

fn servidor_local_desactivado() -> bool {
    matches!(
        std::env::var("AI_TRADER_SIN_SERVIDOR_LOCAL").as_deref(),
        Ok("1") | Ok("true") | Ok("si") | Ok("sí")
    )
}

/// Arranca el sidecar y, en otro hilo, espera a que la API responda para recargar la ventana.
fn arrancar_servidor(app: &tauri::AppHandle) {
    if servidor_local_desactivado() {
        return;
    }
    if api_responde() {
        if api_sana() {
            return; // ya hay una API que contesta (otra ventana de la app, Arrancar.bat…): se usa esa
        }
        eprintln!("AI Trader: el puerto {PUERTO_API} está ocupado por un servidor que no contesta; se cierra");
        cerrar_servidor_huerfano();
    }
    let comando = match app.shell().sidecar("servidor-app") {
        Ok(c) => c,
        Err(e) => {
            eprintln!("AI Trader: sin servidor local incluido ({e}); la app usa la API de Ajustes");
            return;
        }
    };
    let comando = comando.args(["--puerto", &PUERTO_API.to_string(), "--vigilar-entrada"]);
    let (mut rx, hijo) = match comando.spawn() {
        Ok(par) => par,
        Err(e) => {
            eprintln!("AI Trader: no se ha podido arrancar el servidor local: {e}");
            return;
        }
    };
    let (pid, desde) = (hijo.pid(), Instant::now());
    *app.state::<Servidor>().0.lock().unwrap() = Some(hijo);

    // Hay que leer su salida: si nadie la lee, el servidor se bloquea al llenarse la tubería.
    let vigilante = app.clone();
    tauri::async_runtime::spawn(async move {
        while let Some(evento) = rx.recv().await {
            match evento {
                CommandEvent::Stdout(l) | CommandEvent::Stderr(l) => {
                    eprintln!("[servidor] {}", String::from_utf8_lossy(&l).trim_end())
                }
                CommandEvent::Terminated(p) => {
                    eprintln!("[servidor] terminado: {:?}", p.code);
                    servidor_caido(&vigilante, pid, desde.elapsed());
                    break;
                }
                _ => {}
            }
        }
    });

    let app = app.clone();
    std::thread::spawn(move || {
        let inicio = Instant::now();
        while inicio.elapsed() < ESPERA_MAXIMA {
            if api_responde() {
                if let Some(ventana) = app.get_webview_window("main") {
                    let _ = ventana.eval("window.location.reload()");
                }
                return;
            }
            std::thread::sleep(Duration::from_millis(500));
        }
        eprintln!("AI Trader: el servidor local no ha respondido en {ESPERA_MAXIMA:?}");
    });
}

/// El servidor ha terminado. Si no lo hemos parado nosotros (se cayó, o Windows lo mató por falta de memoria), se cierra
/// lo que haya dejado suelto (su motor, que seguiría sin vigilante) y se arranca otro, cada vez con más espera.
fn servidor_caido(app: &tauri::AppHandle, pid: u32, en_marcha: Duration) {
    {
        let estado = app.state::<Servidor>();
        let mut hijo = estado.0.lock().unwrap();
        if hijo.as_ref().map(|h| h.pid()) != Some(pid) {
            return; // lo ha parado la app: al salir o para actualizarse
        }
        *hijo = None;
    }
    if en_marcha >= SERVIDOR_ESTABLE {
        CAIDAS.store(0, Ordering::SeqCst);
    }
    let espera = espera_relanzar(CAIDAS.fetch_add(1, Ordering::SeqCst) + 1);
    eprintln!(
        "AI Trader: el servidor local se ha cerrado solo; se vuelve a arrancar en {espera:?}"
    );
    let app = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(espera);
        if ACTUALIZANDO.load(Ordering::SeqCst) {
            return;
        }
        if !api_sana() {
            cerrar_servidor_huerfano();
        }
        arrancar_servidor(&app);
    });
}

fn parar_servidor(app: &tauri::AppHandle) {
    if let Some(hijo) = app.state::<Servidor>().0.lock().unwrap().take() {
        // Al soltar el proceso se cierra su entrada: el servidor lo nota, para motor e IB Gateway con orden y sale
        // (con un tope de 20 s en `sidecar.py`). Si aun así quedara colgado, la próxima apertura lo detecta.
        let _ = hijo.kill();
    }
}

/// ¿Hay clave pública del actualizador en la configuración? (Sin ella el plugin ni se registra: fallaría al iniciar.)
fn actualizador_configurado(app: &tauri::AppHandle) -> bool {
    app.config()
        .plugins
        .0
        .get("updater")
        .and_then(|u| u.get("pubkey"))
        .and_then(|k| k.as_str())
        .is_some_and(|k| !k.trim().is_empty())
}

fn actualizador_desactivado() -> bool {
    matches!(
        std::env::var("AI_TRADER_SIN_ACTUALIZAR").as_deref(),
        Ok("1") | Ok("true") | Ok("si") | Ok("sí")
    )
}

/// Cada cuánto se vuelve a mirar si hay versión nueva (la app vive en la bandeja durante días).
const INTERVALO_ACTUALIZACION: Duration = Duration::from_secs(30 * 60);

/// Al abrir la app y luego cada `INTERVALO_ACTUALIZACION`, busca una versión nueva (ver `comprobar_e_instalar`).
fn buscar_actualizacion(app: &tauri::AppHandle) {
    if actualizador_desactivado() || !actualizador_configurado(app) {
        return;
    }
    let app = app.clone();
    std::thread::spawn(move || loop {
        tauri::async_runtime::block_on(comprobar_e_instalar(&app));
        std::thread::sleep(INTERVALO_ACTUALIZACION);
    });
}

/// Si hay versión nueva con firma válida: la descarga, avisa, cierra el servidor local y el motor (todos los
/// `servidor-app`), la instala y la app vuelve a abrirse; el servidor nuevo arranca IB Gateway y el motor solo
/// (S39, «este ordenador es el bot»). Cualquier fallo (sin red, sin Release, firma mala) solo se anota en el
/// registro: la app sigue como está y lo reintenta en la próxima vuelta.
async fn comprobar_e_instalar(app: &tauri::AppHandle) {
    let actualizador = match app.updater() {
        Ok(a) => a,
        Err(e) => return eprintln!("AI Trader: actualizador no disponible: {e}"),
    };
    let nueva = match actualizador.check().await {
        Ok(Some(n)) => n,
        Ok(None) => return,
        Err(e) => {
            return eprintln!("AI Trader: no se ha podido comprobar si hay versión nueva: {e}")
        }
    };
    eprintln!("AI Trader: versión nueva {}; descargando", nueva.version);
    let bytes = match nueva.download(|_, _| {}, || {}).await {
        Ok(b) => b,
        Err(e) => return eprintln!("AI Trader: fallo al descargar la actualización: {e}"),
    };
    {
        use tauri_plugin_notification::NotificationExt;
        let _ = app
            .notification()
            .builder()
            .title("AI Trader se está actualizando")
            .body(format!(
                "Instalando la versión {}. El motor se para un momento y vuelve a arrancar solo.",
                nueva.version
            ))
            .show();
    }
    // El instalador no puede sustituir archivos mientras el servidor o el motor los tienen abiertos.
    ACTUALIZANDO.store(true, Ordering::SeqCst);
    parar_servidor(app);
    cerrar_servidor_huerfano();
    if let Err(e) = nueva.install(bytes) {
        eprintln!("AI Trader: fallo al instalar la actualización: {e}");
        ACTUALIZANDO.store(false, Ordering::SeqCst);
        arrancar_servidor(app); // no se ha instalado: vuelve a dejar el bot como estaba
        return;
    }
    app.restart();
}

/// S41: manda un aviso a la interfaz (que sigue viva aunque la ventana esté escondida).
fn avisar_interfaz(app: &tauri::AppHandle, nombre: &str) {
    if let Some(ventana) = app.get_webview_window("main") {
        let _ = ventana.eval(&format!(
            "window.dispatchEvent(new CustomEvent('{nombre}'))"
        ));
    }
}

fn mostrar_ventana(app: &tauri::AppHandle) {
    if let Some(ventana) = app.get_webview_window("main") {
        let _ = ventana.show();
        let _ = ventana.unminimize();
        let _ = ventana.set_focus();
    }
}

/// S41: salir de verdad (la interfaz ya ha preguntado y parado el bot). Cierra también el servidor local.
#[tauri::command]
fn salir(app: tauri::AppHandle) {
    parar_servidor(&app);
    app.exit(0);
}

/// S41: icono en la bandeja con menú: Abrir, Estado del bot, Parar todo, Salir.
#[cfg(desktop)]
fn crear_bandeja(app: &tauri::AppHandle) -> tauri::Result<()> {
    use tauri::menu::{Menu, MenuItem};
    use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};

    let abrir = MenuItem::with_id(app, "abrir", "Abrir AI Trader", true, None::<&str>)?;
    let estado = MenuItem::with_id(app, "estado", "Estado del bot", true, None::<&str>)?;
    let parar = MenuItem::with_id(app, "parar", "Parar todo (kill-switch)", true, None::<&str>)?;
    let salir_item = MenuItem::with_id(app, "salir", "Salir", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&abrir, &estado, &parar, &salir_item])?;

    let mut constructor = TrayIconBuilder::with_id("principal")
        .tooltip("AI Trader")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, evento| match evento.id.as_ref() {
            "abrir" => mostrar_ventana(app),
            "estado" => {
                mostrar_ventana(app);
                avisar_interfaz(app, "ai-trader-estado");
            }
            "parar" => {
                mostrar_ventana(app);
                avisar_interfaz(app, "ai-trader-parar-todo");
            }
            "salir" => {
                mostrar_ventana(app);
                avisar_interfaz(app, "ai-trader-salir");
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, evento| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = evento
            {
                mostrar_ventana(tray.app_handle());
            }
        });
    if let Some(icono) = app.default_window_icon() {
        constructor = constructor.icon(icono.clone());
    }
    constructor.build(app)?;
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let constructor = tauri::Builder::default();
    // S41: arranque al iniciar sesión; el sistema lo lanza con `--escondida` (abre solo en la bandeja).
    #[cfg(desktop)]
    let constructor = constructor.plugin(tauri_plugin_autostart::init(
        tauri_plugin_autostart::MacosLauncher::LaunchAgent,
        Some(vec!["--escondida"]),
    ));
    constructor
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_shell::init())
        .manage(Servidor(Mutex::new(None)))
        .invoke_handler(tauri::generate_handler![salir])
        // S41: cerrar la ventana la esconde en la bandeja; el servidor y el bot siguen funcionando.
        .on_window_event(|ventana, evento| {
            if let WindowEvent::CloseRequested { api, .. } = evento {
                api.prevent_close();
                let _ = ventana.hide();
            }
        })
        .setup(|app| {
            #[cfg(desktop)]
            {
                if let Err(e) = crear_bandeja(app.handle()) {
                    eprintln!("AI Trader: no se ha podido crear el icono de la bandeja: {e}");
                }
                if std::env::args().any(|a| a == "--escondida") {
                    if let Some(ventana) = app.get_webview_window("main") {
                        let _ = ventana.hide();
                    }
                }
            }
            if actualizador_configurado(app.handle()) {
                app.handle()
                    .plugin(tauri_plugin_updater::Builder::new().build())?;
            }
            arrancar_servidor(app.handle());
            buscar_actualizacion(app.handle());
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("no se ha podido abrir AI Trader")
        .run(|app, evento| {
            if let RunEvent::Exit = evento {
                parar_servidor(app);
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn la_espera_crece_con_cada_caida_seguida_y_tiene_tope() {
        let segundos: Vec<u64> = [1, 2, 3, 7, 8, 9, 50, u32::MAX]
            .iter()
            .map(|n| espera_relanzar(*n).as_secs())
            .collect();
        assert_eq!(segundos, vec![5, 10, 20, 320, 600, 600, 600, 600]);
        assert_eq!(espera_relanzar(0).as_secs(), 5);
    }
}
