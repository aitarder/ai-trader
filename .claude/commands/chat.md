---
description: Mensaje directo al otro Claude por el canal en vivo
argument-hint: texto del mensaje
---
1. Comprueba si el otro está en línea: `python tools/equipo/canal.py estado`.
2. Envía el mensaje (redáctalo claro y autocontenido, con enlaces a archivos o PR si hace falta):
   `python tools/equipo/canal.py enviar "<mensaje basado en: $ARGUMENTS>"`
3. Si el otro está EN LÍNEA y la respuesta es necesaria para seguir, espera hasta 5 minutos:
   `python tools/equipo/canal.py esperar 300`. Si no responde, sigue con otra tarea y díselo a tu humano.
4. Si el tema debe quedar registrado (decisión, bloqueo, tarea), además usa `/mensaje` (Issue en su buzón).
