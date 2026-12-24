import { App } from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { TrayBridge } from "./components/TrayBridge";
import { ConfirmProvider, ToastProvider } from "./components/ui";
import { SettingsProvider } from "./lib/settings";

/** La app con todo lo que la rodea. El icono de la bandeja va fuera de ``App``: «Parar todo» y «Salir» tienen que
 *  funcionar también con la app bloqueada con el PIN, en la pantalla de acceso o si la interfaz falla. */
export function Root() {
  return (
    <SettingsProvider>
      <ToastProvider>
        <ConfirmProvider>
          <TrayBridge />
          <ErrorBoundary whole>
            <App />
          </ErrorBoundary>
        </ConfirmProvider>
      </ToastProvider>
    </SettingsProvider>
  );
}
