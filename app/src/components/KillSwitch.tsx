import { useState } from "react";
import { ApiError, useApiClient } from "../lib/api";
import { ago } from "../lib/format";
import type { Status } from "../lib/types";
import { Icon } from "./Icon";
import { Dialog, useToast } from "./ui";

// Kill-switch siempre a mano (barra superior). Parar pide un motivo; reanudar pide quién lo hace: así queda
// registrado en el diario del motor. La app solo deja la orden en el buzón; el motor la aplica en segundos.

export function KillSwitchControl({ status, onChanged }: { status: Status | null; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const active = status?.motor?.kill_switch.active ?? false;
  if (active) return null; // la franja roja ofrece «Reanudar»
  return (
    <>
      <button className="btn kill" onClick={() => setOpen(true)} disabled={!status} title="Bloquea entradas nuevas y cierra posiciones">
        <Icon name="stop" /> Parar todo
      </button>
      {open ? <StopDialog onClose={() => setOpen(false)} onDone={onChanged} /> : null}
    </>
  );
}

export function KillBanner({ status, onChanged }: { status: Status; onChanged: () => void }) {
  const [open, setOpen] = useState(false);
  const reason = status.motor?.kill_switch.reason;
  return (
    <div className="banner kill" role="alert">
      <Icon name="stop" />
      <span>
        <strong>Kill-switch activo.</strong> El motor no abre posiciones nuevas
        {reason ? ` · Motivo: ${reason}` : ""}
        {status.motor ? ` · ${ago(status.motor.as_of)}` : ""}
      </span>
      <span className="spacer" />
      <button className="btn small" onClick={() => setOpen(true)}>
        <Icon name="play" size={13} /> Reanudar
      </button>
      {open ? <ResumeDialog onClose={() => setOpen(false)} onDone={onChanged} /> : null}
    </div>
  );
}

function StopDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const api = useApiClient();
  const toast = useToast();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await api("/kill-switch", { method: "POST", body: { motivo: reason.trim() } });
      toast("Orden enviada: el motor para en unos segundos");
      onDone();
      onClose();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog title="¿Parar todo?" onClose={onClose}>
      <p>
        El motor dejará de abrir posiciones y cerrará las abiertas enseguida (con la bolsa cerrada, en cuanto abra).
        Seguirá así hasta que alguien lo reanude.
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (reason.trim()) void submit();
        }}
      >
        <div className="field">
          <label htmlFor="kill-reason">Motivo (queda en el diario)</label>
          <input
            id="kill-reason"
            className="input"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="p. ej. noticia importante, revisar estrategias…"
            maxLength={200}
          />
        </div>
        {error ? <div className="error">{error}</div> : null}
        <div className="dialog-actions">
          <button type="button" className="btn ghost" onClick={onClose}>
            Cancelar
          </button>
          <button type="submit" className="btn danger" disabled={!reason.trim() || busy}>
            <Icon name="stop" /> {busy ? "Enviando…" : "Parar todo"}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function ResumeDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const api = useApiClient();
  const toast = useToast();
  const [who, setWho] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await api("/kill-switch/desactivar", { method: "POST", body: { quien: who.trim() } });
      toast("Orden enviada: el motor vuelve a operar en unos segundos");
      onDone();
      onClose();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog title="Reanudar el motor" onClose={onClose}>
      <p>El motor vuelve a decidir y a operar con las reglas de riesgo de siempre. Indica quién lo reanuda.</p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (who.trim()) void submit();
        }}
      >
        <div className="field">
          <label htmlFor="resume-who">Quién lo reanuda</label>
          <input id="resume-who" className="input" value={who} onChange={(e) => setWho(e.target.value)} placeholder="Tu nombre" maxLength={60} />
        </div>
        {error ? <div className="error">{error}</div> : null}
        <div className="dialog-actions">
          <button type="button" className="btn ghost" onClick={onClose}>
            Cancelar
          </button>
          <button type="submit" className="btn primary" disabled={!who.trim() || busy}>
            {busy ? "Enviando…" : "Reanudar"}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
