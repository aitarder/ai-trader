# Versión 2 · Especificación de Carlos (9 de diciembre de 2026)

> Esto es lo que hay que construir, **al pie de la letra**. Se implementa como algo **nuevo que se añade**:
> no se borra ni se rompe nada de lo que ya existe (regla del 8 de diciembre). Lo existente se aprovecha solo
> como base cuando sirve. El plan por bloques está en `docs/TAREAS.md`, sección «Etapa 4 · Versión 2».

## El mensaje de Carlos, tal cual

> «que el bot que opera tenga machine learning, que pueda hacer paper trading en el pasado y en el presente, que
> pueda operar con dinero real cuando a nosotros nos parece, que su objetivo siempre sea ser seguro pero rentable,
> que sebas y yo podamos ver desde la misma aplicación en diferentes dispositivos el mismo bot hacer paper trading y
> operaciones reales. en cuanto a la aplicación, que se pueda descargar en windows en linux y en todo, con un
> instalador para cada uno, no que tengas que descargarte mil carpetas de linux, y que lo de inicio de sesión y
> conexion con el bot y las apis estén todas dentro de la aplicación y que la aplicación tenga un sistema
> antihacking y antivirus. queremos que el bot también opere en todas las acciones en tiempo real mientras esté
> abierto, que pueda también operar en todos los activos, cuantos más mejor, pero que todo eso se pueda observar
> desde la aplicación.»

## Qué significa cada punto (acordado con Carlos)

1. **Machine learning.** Tres trabajos: (a) decidir cuánto peso dar a cada estrategia según su historial y el
   tipo de mercado; (b) **filtrar señales malas** (probabilidad de que una señal concreta gane tras costes; si es
   baja, no se opera); (c) reentrenar cada cierto tiempo sin mirar el futuro, guardando cada versión del modelo
   para poder volver atrás.
2. **Paper en el pasado y en el presente.** Pasado: desde la app, elegir fechas, activos y estrategias, pulsar
   «Probar» y ver curva, operaciones y motivos (point-in-time, costes reales). Presente: paper en IBKR **y** paper
   interno del bot con precios reales (para probar varias versiones a la vez sin pisarse). Informe semanal
   «presente frente a lo que habría dicho el backtest».
3. **Dinero real cuando lo decidan.** Interruptor «Dinero real» en la app con **confirmación de los dos**, tope de
   capital y pérdida máxima; solo para estrategias que aprobaron validación y paper; empieza con poco capital y
   sube si va bien; botón «parar todo» siempre visible. Por defecto sigue todo bloqueado como hoy.
4. **Seguro pero rentable.** Seguro: riesgo fijo por operación, stop en el broker, pérdida máxima diaria y total,
   botón de emergencia, diversificación, nada sin validar. Rentable: pagar menos al operar (órdenes limitadas,
   evitar la apertura), diversificar, quitar automáticamente lo que pierde y dar peso a lo que gana, operar menos
   pero mejor. La app enseña siempre «cuánto gana» y «cuánto podría perder en un mal día».
5. **El mismo bot en varios aparatos.** El bot corre en un solo sitio; cada uno inicia sesión con su usuario desde
   su ordenador o su móvil y ve lo mismo en directo, en paper y en real. Red privada **Tailscale** (gratis), sin
   nada abierto a internet, configurada desde la app sin comandos. Quién está conectado, quién hizo qué, notas.
6. **Instalador para cada sistema.** Un solo archivo por sistema, con todo dentro: Windows `.exe`, Mac `.dmg`,
   Linux **AppImage** (+ `.deb`). Al abrir, arranca el motor solo y va a la pantalla principal. Actualizaciones
   automáticas.
7. **Inicio de sesión y conexiones dentro de la app.** Asistente de primer arranque: cuenta del equipo, dónde corre
   el bot, IBKR (paper, inicio de sesión automático), IA (Claude u Ollama), fuentes gratis (Finnhub, Alpha
   Vantage), botón «Probar conexión» con tick verde. Claves **cifradas en el llavero del sistema**, nunca en
   archivos. Todo editable después en Ajustes.
8. **Antihacking y antivirus.** Antihacking: claves en el llavero, bloqueo de la app con PIN, Tailscale con
   verificación en dos pasos, llave por usuario revocable, bloqueo tras intentos fallidos, registro de todo, dinero
   real con confirmación de los dos, revisión automática de librerías vulnerables, actualizaciones firmadas.
   Antivirus: analizar cada instalador con **ClamAV** antes de publicarlo y comprobar al arrancar que nadie ha
   modificado los archivos de la app. (Firmar para quitar el aviso de Windows cuesta ~10 USD/mes: opcional.)
9. **Todas las acciones en tiempo real mientras esté abierto.** Datos en tiempo real gratis de IBKR (Cboe One + IEX)
   con límite de ~100 activos a la vez: cada mañana un **escáner** revisa el mercado entero y elige los ~100 con más
   oportunidad y liquidez; se vigilan en directo toda la sesión; rotación durante el día si aparece algo mejor.
10. **Todos los activos, cuantos más mejor.** Gratis: acciones y ETF de EE. UU. (incluidos bonos, oro, materias
    primas, inmuebles, otros países), acciones europeas y cripto. Futuros: con paquete de datos de 10 USD/mes
    (gratis si se generan 30 USD de comisiones). Divisas: con IBKR. Cada activo nuevo pasa validación antes de operar.
11. **Todo observable desde la app.** Pantallas nuevas (sin quitar ninguna): Mercado en vivo, Escáner, Cartera,
    Riesgo, Paper frente a real, y notificaciones en ordenador y móvil.
