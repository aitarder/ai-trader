//! Envoltorio de escritorio de AI Trader. Solo abre la ventana con la interfaz (React) y da notificaciones
//! nativas. No habla con el broker ni guarda claves: la interfaz se conecta a la API local del motor.

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .run(tauri::generate_context!())
        .expect("no se ha podido abrir AI Trader");
}
