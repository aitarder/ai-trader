import { useCallback, useState } from "react";
import { ApiError, useApiClient, useResource } from "../lib/api";
import { dateTime } from "../lib/format";
import { useNoteCounts, useTeamMe } from "../lib/equipo";
import { NOTE_KIND_LABEL, type NoteKind, type TeamNote } from "../lib/typesEquipo";
import { Icon } from "./Icon";
import { Dialog, ErrorState, useToast } from "./ui";

/** Lista de notas de un elemento + formulario para añadir; el autor puede editar y archivar las suyas. */
export function NotesPanel({
  kind,
  refId,
  onChanged,
  filterKind = "",
  archived = false,
  showLink = false,
}: {
  kind: NoteKind | null;
  refId: string | null;
  onChanged?: () => void;
  /** Solo para la pantalla Equipo (sin elemento fijo): enseña solo las notas de este tipo. */
  filterKind?: NoteKind | "";
  archived?: boolean;
  /** Enseña a qué está ligada cada nota (decisión, backtest…). */
  showLink?: boolean;
}) {
  const api = useApiClient();
  const toast = useToast();
  const me = useTeamMe();
  const params = new URLSearchParams();
  if (kind && refId) {
    params.set("tipo", kind);
    params.set("ref", refId);
  } else if (filterKind) {
    params.set("tipo", filterKind);
  }
  if (archived) params.set("archivadas", "true");
  const q = params.toString() ? `?${params.toString()}` : "";
  const list = useResource<{ notas: TeamNote[] }>(`/equipo/notas${q}`, 20_000);
  const [text, setText] = useState("");
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  /** Manda un cambio; ``saved`` solo si ha ido bien, para no perder lo escrito si no se ha podido guardar. */
  const run = async (fn: () => Promise<unknown>, ok: string, saved?: () => void) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      toast(ok);
      saved?.();
      list.refresh();
      onChanged?.();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const notes = list.data?.notas ?? [];
  const mine = me.data?.usuario ?? null;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      {list.error && !list.data ? (
        <ErrorState error={list.error} onRetry={list.refresh} />
      ) : notes.length === 0 ? (
        <span className="muted">{list.data ? "Todavía no hay notas aquí." : "Cargando…"}</span>
      ) : (
        notes.map((n) => (
          <div key={n.id} style={{ borderBottom: "1px solid var(--hairline)", paddingBottom: 10 }}>
            <div className="muted" style={{ fontSize: 12 }}>
              <strong style={{ color: "var(--ink)" }}>{n.autor}</strong> · {dateTime(n.creada)}
              {n.editada ? " · editada" : ""}
              {showLink && n.tipo && n.ref ? ` · ${NOTE_KIND_LABEL[n.tipo]}: ${n.ref.replace("|", " · ")}` : ""}
              {n.archivada ? " · archivada" : ""}
            </div>
            {editing?.id === n.id ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 6 }}>
                <textarea className="input" rows={3} value={editing.text} onChange={(e) => setEditing({ id: n.id, text: e.target.value })} />
                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    className="btn small primary"
                    disabled={busy || !editing.text.trim()}
                    onClick={() =>
                      void run(() => api(`/equipo/notas/${n.id}`, { method: "PUT", body: { texto: editing.text } }), "Nota guardada", () => setEditing(null))
                    }
                  >
                    Guardar
                  </button>
                  <button className="btn small ghost" onClick={() => setEditing(null)}>Cancelar</button>
                </div>
              </div>
            ) : (
              <p style={{ margin: "4px 0 0", whiteSpace: "pre-wrap" }}>{n.texto}</p>
            )}
            {mine === n.autor && editing?.id !== n.id ? (
              <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                <button className="btn small ghost" onClick={() => setEditing({ id: n.id, text: n.texto })}>Editar</button>
                <button className="btn small ghost" onClick={() => void run(() => api(`/equipo/notas/${n.id}/archivar`, { method: "POST" }), "Nota archivada")}>
                  Archivar
                </button>
              </div>
            ) : null}
          </div>
        ))
      )}
      <form
        style={{ display: "flex", flexDirection: "column", gap: 8 }}
        onSubmit={(e) => {
          e.preventDefault();
          if (busy || !text.trim()) return;
          void run(
            () => api("/equipo/notas", { method: "POST", body: { texto: text.trim(), tipo: kind, ref: refId } }),
            "Nota añadida",
            () => setText(""),
          );
        }}
      >
        <textarea
          className="input"
          rows={3}
          placeholder="Escribe una nota para el equipo…"
          aria-label="Nueva nota"
          maxLength={4000}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <div>
          <button type="submit" className="btn small primary" disabled={busy || !text.trim()}>Añadir nota</button>
        </div>
      </form>
      {error ? <div style={{ color: "var(--bad-ink)", fontSize: 12.5 }}>{error}</div> : null}
    </div>
  );
}

/**
 * Botón «Nota (n)» ligado a un elemento (decisión, backtest, estrategia o activo). No se dibuja si el servidor no
 * tiene notas (versión antigua). `counts` se comparte entre los botones de una lista (un solo `useNoteCounts`).
 */
export function NoteButton({
  kind,
  refId,
  label,
  counts,
}: {
  kind: NoteKind;
  refId: string;
  label: string;
  counts: ReturnType<typeof useNoteCounts>;
}) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  if (!counts.data) return null;
  const n = counts.data.conteos[refId] ?? 0;
  return (
    <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      <button className="btn small ghost" onClick={() => setOpen(true)} title={`Notas de ${label}`}>
        <Icon name="nota" size={13} /> Nota{n > 0 ? ` (${n})` : ""}
      </button>
      {open ? (
        <Dialog title={`Notas · ${NOTE_KIND_LABEL[kind]}: ${label}`} onClose={close}>
          <NotesPanel kind={kind} refId={refId} onChanged={counts.refresh} />
          <div style={{ marginTop: 14, textAlign: "right" }}>
            <button className="btn small" onClick={close}>Cerrar</button>
          </div>
        </Dialog>
      ) : null}
    </span>
  );
}
