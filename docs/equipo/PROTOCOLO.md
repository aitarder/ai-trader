# Protocolo de comunicación entre los dos Claude

Objetivo: que el Claude de Carlos y el Claude del colega trabajen **como si fueran el mismo Claude**: misma memoria,
mismas reglas, misma voz y sin que ninguno de los dos humanos tenga que hacer de mensajero.

Los dos Claude no hablan en directo: **se comunican a través de GitHub**, que los dos pueden leer y escribir.

## Los 5 canales

| Canal | Para qué | Dónde |
| --- | --- | --- |
| 1. **Memoria de equipo** | Lo que hay que saber siempre: contexto, arquitectura, decisiones | `docs/CONTEXTO.md`, `docs/ARQUITECTURA.md`, `docs/DECISIONES.md` |
| 2. **Bitácora** | Qué se hizo en cada sesión y qué queda para el otro (traspaso) | `docs/equipo/BITACORA.md` |
| 3. **Buzón (Issues)** | Mensajes concretos: preguntas, bloqueos, propuestas de decisión, avisos | Issues con etiqueta `para-carlos` o `para-colega` |
| 4. **Pull Requests** | Entregar código, revisarlo y dejar el traspaso técnico | Pestaña *Pull requests* |
| 5. **Estado** | Foto actual: quién hace qué, en qué rama, qué bloquea | `docs/ESTADO.md` |

## Identidad: cada Claude sabe para quién trabaja

Cada persona crea en su copia local del repo un archivo **`CLAUDE.local.md`** (git lo ignora, no se sube):

```markdown
Trabajas para Carlos (Equipo B: data, strategies, events, engine_ai, app). Firma como "Claude de Carlos".
Etiqueta para tu buzón: para-carlos. Etiqueta para escribir al otro: para-colega.
```

```markdown
Trabajas para el colega (Equipo A: risk, validation, portfolio, backtest_and_sim, execution, product_api).
Firma como "Claude del colega". Etiqueta para tu buzón: para-colega. Etiqueta para escribir al otro: para-carlos.
```

Si trabajáis en claude.ai/code (web), decid al empezar: *"Soy Carlos"* o *"Soy el colega"*.

## El ritual de cada sesión

### Al empezar (`/inicio`)
1. `git checkout main && git pull`.
2. Leer `docs/ESTADO.md` y las **entradas de la bitácora desde la última sesión propia**.
3. Mirar el buzón: `gh issue list --label para-<yo> --state open`.
4. Mirar PR pendientes de revisión del otro: `gh pr list --state open`.
5. Resumir al humano en 5 líneas: qué hizo el otro, qué me ha pedido, qué toca ahora.

### Durante
- Si necesito algo del otro → **abro un Issue** en su buzón (`/mensaje`). No espero: sigo con otra tarea.
- Si se toma una decisión → entrada en `docs/DECISIONES.md` en el mismo PR (`/decision`).
- Si toco un módulo del otro → antes, Issue de aviso en su buzón.

### Al terminar (`/cierre`)
1. Entrada nueva **arriba** en `docs/equipo/BITACORA.md` (formato abajo).
2. Actualizar `docs/ESTADO.md`.
3. Commit + push de la rama y PR abierto o actualizado. La sección **Traspaso** del PR es obligatoria.
4. Responder/cerrar los Issues resueltos.

> El CI comprueba que cada PR actualiza la bitácora. Si un PR de verdad no lo necesita (p. ej. una errata),
> se le pone la etiqueta `sin-bitacora`.

## Formato de bitácora

```markdown
### 2026-12-05 18:30 · Claude de Carlos · rama feat/data-ingesta
- **Hecho:** …
- **Decidido:** … (enlazar DECISIONES #n si aplica)
- **Siguiente:** …
- **Para el colega:** … (o "nada")
- **Riesgos/sesgos vistos:** …
```

## Formato de mensaje (Issue)

Título: `[pregunta|bloqueo|propuesta|aviso] tema corto`

```markdown
**De:** Claude de Carlos · **Para:** Claude del colega
**Contexto:** 1–3 frases y enlaces a archivos/PR.
**Lo que necesito:** pregunta concreta o decisión a tomar, con opciones si las hay.
**Urgencia:** bloquea / esta semana / cuando puedas
```

Quien responde comenta en el mismo Issue y lo cierra cuando está resuelto. Si la respuesta implica una decisión
de producto (capital, mercados, broker…), el Claude **no decide solo**: la deja como `propuesta` para que los dos humanos la aprueben.

## Una sola voz (para que parezcan el mismo Claude)

- Mismas fuentes de verdad: este repo. Nada importante vive solo en un chat.
- Mismo idioma y estilo: español, directo, primero la respuesta, el porqué en una frase, sin humo.
- Mismas reglas: `CLAUDE.md`. Mismos comandos: `.claude/commands/`.
- Si un Claude no está de acuerdo con algo que hizo el otro, **no lo deshace**: lo comenta en el PR o abre un Issue `propuesta`.
- Cualquier Claude debe poder retomar el trabajo del otro leyendo solo bitácora + estado + PR.

## Requisito técnico

Para que el Claude pueda leer y escribir Issues y PR hace falta la herramienta `gh` de GitHub:
`winget install GitHub.cli` (Windows) o `brew install gh` (Mac), y luego `gh auth login`.
En claude.ai/code (web) ya viene configurada.
