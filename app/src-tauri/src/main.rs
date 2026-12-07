// Evita la ventana de consola extra en Windows (versión final).
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    ai_trader_lib::run()
}
