import type { Activity, Connected, Invite, Member, NoteKind, TeamMe, TeamNote } from "./typesEquipo";

// Modo demostración del modo equipo: dos usuarios ficticios y notas que viven solo en memoria.

const ME = "carlos";

const state: { notes: TeamNote[]; seq: number; invites: Invite[] } = { notes: [], seq: 0, invites: [] };

function seed(now: number): void {
  if (state.notes.length > 0) return;
  const t = (min: number) => new Date(now - min * 60_000).toISOString();
  state.notes = [
    { id: "n1", autor: "sebas", creada: t(95), editada: null, texto: "El stop de QQQ me parece justo; vigilar si baja de 480.", tipo: "activo", ref: "QQQ", archivada: false },
    { id: "n2", autor: "carlos", creada: t(300), editada: null, texto: "Probar este backtest otra vez con más años de datos.", tipo: "backtest", ref: "demo", archivada: false },
    { id: "n3", autor: "carlos", creada: t(1500), editada: null, texto: "Idea: mirar si la tendencia pesa demasiado en lateral.", tipo: null, ref: null, archivada: false },
  ];
  state.seq = 3;
}

function activity(now: number): Activity[] {
  const t = (min: number) => new Date(now - min * 60_000).toISOString();
  return [
    { id: "a1", at: t(12), usuario: "sebas", accion: "chat", detalle: { pregunta: "¿Por qué se bloqueó la última operación?" } },
    { id: "a2", at: t(95), usuario: "sebas", accion: "nota", detalle: { texto: "El stop de QQQ me parece justo" } },
    { id: "a3", at: t(240), usuario: "carlos", accion: "backtest", detalle: { desde: "2015-01-01" } },
    { id: "a4", at: t(600), usuario: "carlos", accion: "capital", detalle: { valor: 10000 } },
    { id: "a5", at: t(1500), usuario: "sebas", accion: "validacion", detalle: { rapido: true } },
  ];
}

export function demoEquipoRequest(method: string, url: URL, body: Record<string, unknown>, now: number): unknown {
  const route = `${method} ${url.pathname}`;
  seed(now);
  const q = url.searchParams;
  if (route === "GET /equipo/yo") {
    const me: TeamMe = { usuario: ME, modo_equipo: true, equipo: ["carlos", "sebas"], tipos_nota: ["decision", "backtest", "estrategia", "activo"] };
    return me;
  }
  if (route === "GET /equipo/estado") return { hay_equipo: true, nombre_equipo: "Carlos y Sebas" };
  if (route === "GET /equipo/miembros") {
    const miembros: Member[] = [
      { usuario: "carlos", origen: "app", desde: new Date(now - 9 * 86_400_000).toISOString() },
      { usuario: "sebas", origen: "app", desde: new Date(now - 8 * 86_400_000).toISOString() },
    ];
    return { nombre_equipo: "Carlos y Sebas", yo: ME, miembros };
  }
  if (route === "GET /equipo/invitaciones") return { invitaciones: state.invites };
  if (route === "POST /equipo/invitaciones") {
    const codigo = Math.random().toString(36).slice(2, 10).toUpperCase().padEnd(8, "X");
    const inv: Invite = {
      codigo,
      creada_por: ME,
      creada: new Date(now).toISOString(),
      caduca: new Date(now + 48 * 3_600_000).toISOString(),
      usada_por: null,
      estado: "activa",
    };
    state.invites.unshift(inv);
    return inv;
  }
  const revoke = /^DELETE \/equipo\/invitaciones\/([^/]+)$/.exec(route);
  if (revoke) {
    const inv = state.invites.find((i) => i.codigo === revoke[1]);
    if (!inv) throw new Error("No existe esa invitación");
    inv.estado = "revocada";
    return inv;
  }
  if (/^DELETE \/equipo\/miembros\//.test(route)) return { ok: true, quitado: route.split("/").pop() };
  if (route === "POST /equipo/latido") return { ok: true, usuario: ME };
  if (route === "GET /equipo/conectados") {
    const rows: Connected[] = [
      { usuario: ME, pantalla: "Equipo", visto: new Date(now).toISOString(), hace_segundos: 0 },
      { usuario: "sebas", pantalla: "Backtests", visto: new Date(now - 20_000).toISOString(), hace_segundos: 20 },
    ];
    return { conectados: rows };
  }
  if (route === "GET /equipo/actividad") {
    const u = q.get("usuario");
    const a = q.get("accion");
    const rows = activity(now).filter((x) => (!u || x.usuario === u) && (!a || x.accion === a));
    return { total: rows.length, actividad: rows };
  }
  if (route === "GET /equipo/notas/conteo") {
    const kind = q.get("tipo");
    const conteos: Record<string, number> = {};
    for (const n of state.notes) if (n.tipo === kind && n.ref && !n.archivada) conteos[n.ref] = (conteos[n.ref] ?? 0) + 1;
    return { tipo: kind, conteos };
  }
  if (route === "GET /equipo/notas") {
    const kind = q.get("tipo");
    const ref = q.get("ref");
    const withArchived = q.get("archivadas") === "true";
    const rows = state.notes
      .filter((n) => (withArchived || !n.archivada) && (!kind || n.tipo === kind) && (!ref || n.ref === ref))
      .sort((x, y) => y.creada.localeCompare(x.creada));
    return { total: rows.length, notas: rows };
  }
  if (route === "POST /equipo/notas") {
    const note: TeamNote = {
      id: `n${++state.seq}`,
      autor: ME,
      creada: new Date(now).toISOString(),
      editada: null,
      texto: String(body.texto ?? ""),
      tipo: (body.tipo as NoteKind | null | undefined) ?? null,
      ref: (body.ref as string | null | undefined) ?? null,
      archivada: false,
    };
    state.notes.push(note);
    return note;
  }
  const edit = /^PUT \/equipo\/notas\/([^/]+)$/.exec(route);
  if (edit) {
    const n = state.notes.find((x) => x.id === edit[1]);
    if (!n) throw new Error("No existe esa nota");
    if (n.autor !== ME) throw new Error(`Esa nota es de ${n.autor}: solo su autor puede cambiarla`);
    n.texto = String(body.texto ?? n.texto);
    n.editada = new Date(now).toISOString();
    return n;
  }
  const arch = /^POST \/equipo\/notas\/([^/]+)\/archivar$/.exec(route);
  if (arch) {
    const n = state.notes.find((x) => x.id === arch[1]);
    if (!n) throw new Error("No existe esa nota");
    if (n.autor !== ME) throw new Error(`Esa nota es de ${n.autor}: solo su autor puede cambiarla`);
    n.archivada = q.get("restaurar") !== "true";
    return n;
  }
  return undefined;
}
