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

use std::net::{SocketAddr, TcpStream};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{Manager, RunEvent};
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;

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

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_shell::init())
        .manage(Servidor(Mutex::new(None)))
        .setup(|app| {
            arrancar_servidor(app.handle());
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
