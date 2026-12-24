import { Component, type ReactNode } from "react";
import { Card, Empty } from "./ui";

/**
 * Si una pantalla falla al dibujarse, el fallo se queda en ella. Sin esto React quita la app entera y la ventana se
 * queda en blanco, también el botón «Parar todo».
 */
export class ErrorBoundary extends Component<{ children: ReactNode; whole?: boolean }, { error: Error | null }> {
  override state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: unknown): { error: Error } {
    return { error: error instanceof Error ? error : new Error(String(error)) };
  }

  override render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    const retry = this.props.whole ? () => window.location.reload() : () => this.setState({ error: null });
    return (
      <Card>
        <Empty icon="info" title={this.props.whole ? "La app ha tenido un fallo" : "Esta pantalla ha tenido un fallo"}>
          El bot no depende de ella: sigue funcionando igual. Detalle del fallo: {error.message}
          <br />
          <button className="btn small" style={{ marginTop: 12 }} onClick={retry}>
            {this.props.whole ? "Volver a cargar" : "Volver a intentarlo"}
          </button>
        </Empty>
      </Card>
    );
  }
}
