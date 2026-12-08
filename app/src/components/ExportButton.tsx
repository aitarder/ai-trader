import { useState } from "react";
import { ApiError } from "../lib/api";
import { csvRows, fetchText, inTauri, saveCsv } from "../lib/download";
import { useSettings } from "../lib/settings";
import type { ExportKind } from "../lib/typesFuncional";
import { Icon } from "./Icon";
import { Dialog, useToast } from "./ui";

/** Botón «Exportar CSV» (S7e). ``params`` son los mismos filtros de la pantalla (periodo, activo, etc.). */
export function ExportButton({
  kind,
  params,
  label = "Exportar CSV",
}: {
  kind: ExportKind;
  params?: Record<string, string>;
  label?: string;
}) {
  const { settings } = useSettings();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [ready, setReady] = useState<{ name: string; text: string } | null>(null);

  const run = async () => {
    setBusy(true);
    try {
      const q = new URLSearchParams(params ?? {}).toString();
      const text = await fetchText(settings, `/exportar/${kind}${q ? `?${q}` : ""}`);
      const name = `ai-trader-${kind}-${new Date().toISOString().slice(0, 10)}.csv`;
      if (inTauri()) setReady({ name, text });
      else {
        saveCsv(name, text);
        toast(`Descargado ${name} (${csvRows(text)} filas)`);
      }
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "No se ha podido exportar.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <button className="btn small" onClick={() => void run()} disabled={busy} title="Archivo CSV para Excel u hojas de cálculo">
        <Icon name="table" size={13} /> {busy ? "Preparando…" : label}
      </button>
      {ready ? (
        <Dialog title={`CSV listo · ${csvRows(ready.text)} filas`} onClose={() => setReady(null)}>
          <p className="muted" style={{ marginTop: 0 }}>
            Descárgalo o cópialo y pégalo en una hoja de cálculo. Está en UTF-8 con comas.
          </p>
          <textarea className="input" readOnly rows={8} style={{ width: "100%", fontFamily: "var(--mono)", fontSize: 11.5 }} value={ready.text.slice(0, 4000)} aria-label="Vista previa del CSV" />
          <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 12 }}>
            <button
              className="btn"
              onClick={async () => {
                try {
                  await navigator.clipboard.writeText(ready.text);
                  toast("Copiado al portapapeles");
                } catch {
                  toast("No se ha podido copiar: usa Descargar.");
                }
              }}
            >
              Copiar
            </button>
            <button className="btn primary" onClick={() => saveCsv(ready.name, ready.text)}>Descargar</button>
          </div>
        </Dialog>
      ) : null}
    </>
  );
}
