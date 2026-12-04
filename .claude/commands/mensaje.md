---
description: Dejar un mensaje al otro Claude (Issue en su buzón)
argument-hint: [pregunta|bloqueo|propuesta|aviso] texto
---
Crea un Issue para el otro miembro del equipo con: $ARGUMENTS

- Título: `[tipo] tema corto`. Etiqueta: la del buzón del OTRO (`para-carlos` o `para-colega`); si es una
  propuesta de decisión, añade también `decision`; si bloquea, `bloqueo`.
- Cuerpo con el formato de `docs/equipo/PROTOCOLO.md` (De / Para / Contexto con enlaces / Lo que necesito / Urgencia).
- Comando: `gh issue create --title "..." --body "..." --label para-...`.
- Devuelve el enlace del Issue y sigue con otra tarea que no dependa de la respuesta.
