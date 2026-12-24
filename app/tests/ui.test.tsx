import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Dialog, useToast } from "../src/components/ui";
import { Equipo } from "../src/views/Equipo";
import { Seguridad } from "../src/views/Seguridad";
import { FakeServer, advance, renderWithApp, saveSettings } from "./helpers";

describe("Dialog", () => {
  /** Como en la app: quien lo abre se repinta solo cada poco y pasa cada vez otra función para cerrar. */
  function Parent({ onClose }: { onClose: () => void }) {
    const [, repaint] = useState(0);
    useEffect(() => {
      const t = setInterval(() => repaint((n) => n + 1), 50);
      return () => clearInterval(t);
    }, []);
    return (
      <Dialog title="Prueba" onClose={() => onClose()}>
        <input aria-label="uno" />
        <input aria-label="dos" />
      </Dialog>
    );
  }

  it("no devuelve el cursor al primer campo mientras se escribe en otro", async () => {
    const user = userEvent.setup({ delay: 30 });
    render(<Parent onClose={() => {}} />);
    expect(document.activeElement).toBe(screen.getByLabelText("uno"));
    await user.click(screen.getByLabelText("dos"));
    await user.keyboard("hola mundo");
    expect((screen.getByLabelText("dos") as HTMLInputElement).value).toBe("hola mundo");
  });

  it("Escape cierra, y el cursor vuelve a donde estaba", async () => {
    const closed = vi.fn();
    const button = document.body.appendChild(document.createElement("button"));
    button.focus();
    const view = render(<Parent onClose={closed} />);
    await act(async () => void setTimeout(() => {}, 120));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(closed).toHaveBeenCalledTimes(1);
    view.unmount();
    expect(document.activeElement).toBe(button);
    button.remove();
  });
});

describe("botones que preguntan antes (en la app de Mac no hay window.confirm)", () => {
  let server: FakeServer;
  beforeEach(() => {
    vi.stubGlobal("confirm", () => false);
    saveSettings({});
    server = new FakeServer().withDemoData().install();
  });

  it("quitar el acceso a un miembro del equipo", async () => {
    renderWithApp(<Equipo />);
    fireEvent.click(await screen.findByRole("button", { name: "Miembros" }));
    fireEvent.click(await screen.findByRole("button", { name: "Quitar acceso" }));
    expect(server.sent("DELETE /equipo/miembros/sebas")).toEqual([]); // primero pregunta
    fireEvent.click(screen.getAllByRole("button", { name: "Quitar acceso" }).at(-1)!);
    await vi.waitFor(() => expect(server.sent("DELETE /equipo/miembros/sebas")).toHaveLength(1));
  });

  it("revocar una llave, y no hacerlo si se cancela", async () => {
    renderWithApp(<Seguridad />);
    fireEvent.click(await screen.findByRole("button", { name: "Revocar" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancelar" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Revocar" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Revocar" }).at(-1)!);
    await vi.waitFor(() => expect(server.sent("DELETE /equipo/llaves/sebas")).toHaveLength(1));
  });
});

it("un aviso largo se queda el tiempo de leerlo", async () => {
  vi.useFakeTimers();
  const text = "El motor no ha contestado a tiempo. Puede que sí lo haya hecho: compruébalo antes de repetirlo.";
  function Say() {
    const toast = useToast();
    return <button onClick={() => toast(text)}>avisar</button>;
  }
  renderWithApp(<Say />);
  fireEvent.click(screen.getByText("avisar"));
  await advance(5_000);
  expect(screen.getByText(text)).toBeTruthy();
  await advance(5_000);
  expect(screen.queryByText(text)).toBeNull();
});
