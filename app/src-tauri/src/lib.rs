//! Envoltorio de escritorio de AI Trader. Abre la ventana con la interfaz (React) y da notificaciones nativas.
//! No habla con el broker ni guarda claves: la interfaz se conecta a la API local del motor.
//!
//! S22: si el instalador lleva dentro el servidor (`servidor-app`, sidecar de Tauri hecho con PyInstaller),
//! la app lo arranca al abrirse, espera a que la API responda en 127.0.0.1:8765, recarga la ventana y lo cierra
//! al salir. Reglas (lo más simple):
//! - Si ya hay algo respondiendo en 127.0.0.1:8765 (p. ej. `Arrancar.bat`), no arranca otro: usa ese.
//! - Si la variable de entorno `AI_TRADER_SIN_SERVIDOR_LOCAL=1` está definida (quien use un servidor remoto en
//!   Ajustes y no quiera nada local), no lo arranca.
//! - Si el instalador no lleva el servidor (compilación local sin `tauri.sidecar.conf.json`), sigue como antes.
//!
//! S25: actualizaciones firmadas (plugin updater de Tauri). Solo al abrir la app: busca `latest.json` en la Release
//! fija `app-ultima`, comprueba la firma con la clave pública de `tauri.conf.json` (`plugins.updater.pubkey`), la
//! instala y reinicia. Si esa clave está vacía (aún no se ha generado) o `AI_TRADER_SIN_ACTUALIZAR=1`, no hace nada.

use std::net::{SocketAddr, TcpStream};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{Manager, RunEvent};
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;
use tauri_plugin_updater::UpdaterExt;

const PUERTO_API: u16 = 8765;
const ESPERA_MAXIMA: Duration = Duration::from_secs(120);

/// El proceso del servidor local (si lo hemos arrancado nosotros).
struct Servidor(Mutex<Option<CommandChild>>);

fn api_responde() -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], PUERTO_API));
    TcpStream::connect_timeout(&addr, Duration::from_millis(400)).is_ok()
}

fn servidor_local_desactivado() -> bool {
    matches!(
        std::env::var("AI_TRADER_SIN_SERVIDOR_LOCAL").as_deref(),
        Ok("1") | Ok("true") | Ok("si") | Ok("sí")
    )
}

/// Arranca el sidecar y, en otro hilo, espera a que la API responda para recargar la ventana.
fn arrancar_servidor(app: &tauri::AppHandle) {
    if servidor_local_desactivado() || api_responde() {
        return;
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
    *app.state::<Servidor>().0.lock().unwrap() = Some(hijo);

    // Hay que leer su salida: si nadie la lee, el servidor se bloquea al llenarse la tubería.
    tauri::async_runtime::spawn(async move {
        while let Some(evento) = rx.recv().await {
            match evento {
                CommandEvent::Stdout(l) | CommandEvent::Stderr(l) => {
                    eprintln!("[servidor] {}", String::from_utf8_lossy(&l).trim_end())
                }
                CommandEvent::Terminated(p) => {
                    eprintln!("[servidor] terminado: {:?}", p.code);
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

fn parar_servidor(app: &tauri::AppHandle) {
    if let Some(hijo) = app.state::<Servidor>().0.lock().unwrap().take() {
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

/// Busca una versión nueva; si la hay y su firma es válida, la descarga, para el servidor local, la instala y reinicia.
/// Cualquier fallo (sin red, sin Release, firma mala) solo se anota en el registro: la app sigue como está.
fn buscar_actualizacion(app: &tauri::AppHandle) {
    if actualizador_desactivado() || !actualizador_configurado(app) {
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let actualizador = match app.updater() {
            Ok(a) => a,
            Err(e) => return eprintln!("AI Trader: actualizador no disponible: {e}"),
        };
        let nueva = match actualizador.check().await {
            Ok(Some(n)) => n,
            Ok(None) => return,
            Err(e) => return eprintln!("AI Trader: no se ha podido comprobar si hay versión nueva: {e}"),
        };
        eprintln!("AI Trader: versión nueva {}; descargando", nueva.version);
        let bytes = match nueva.download(|_, _| {}, || {}).await {
            Ok(b) => b,
            Err(e) => return eprintln!("AI Trader: fallo al descargar la actualización: {e}"),
        };
        // El instalador no puede sustituir archivos mientras el servidor local los tiene abiertos.
        parar_servidor(&app);
        if let Err(e) = nueva.install(bytes) {
            return eprintln!("AI Trader: fallo al instalar la actualización: {e}");
        }
        app.restart();
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_shell::init())
        .manage(Servidor(Mutex::new(None)))
        .setup(|app| {
            if actualizador_configurado(app.handle()) {
                app.handle().plugin(tauri_plugin_updater::Builder::new().build())?;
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
