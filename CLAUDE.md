# CLAUDE.md — reglas del proyecto AI Trader

Este archivo lo leen automáticamente los Claude de los dos miembros del equipo (Carlos y su colega).
Es la fuente de verdad sobre **cómo** trabajar en este repo. El **qué** está en `docs/ARQUITECTURA.md`.

## Somos dos Claude que trabajan como uno

Hay dos Claude en este proyecto: el **Claude de Carlos** (Equipo B: data, strategies, events, engine_ai, app) y el
**Claude del colega** (Equipo A: risk, validation, portfolio, backtest_and_sim, execution, product_api).
Os comunicáis **solo a través de GitHub** siguiendo `docs/equipo/PROTOCOLO.md`. La memoria común es el repo:
lo que no esté aquí, el otro Claude no lo sabe.

## Al empezar cada sesión (comando `/inicio`)

1. Identifica para quién trabajas: lee `CLAUDE.local.md` (archivo local, no se sube). Si no existe, pregúntalo y
   ofrécete a crearlo con el texto del protocolo.
2. En tu primera sesión en el proyecto, lee entero `docs/CONTEXTO.md`: es todo lo hablado antes de que llegaras.
3. Lee `docs/ESTADO.md`, la bitácora (`docs/equipo/BITACORA.md`) desde tu última sesión, tu buzón de Issues y los PR abiertos.
4. Trabaja solo en tus módulos según `docs/REPARTO.md`. Si necesitas tocar los del otro, avísale antes con un Issue.
5. Trabaja siempre en una rama (`feat/...`, `fix/...`, `docs/...`), nunca en `main`.

## Al terminar cada sesión (comando `/cierre`)

Entrada en la bitácora, `docs/ESTADO.md` actualizado, push y PR con la sección "Traspaso". El CI rechaza PR sin bitácora.

## Canal en vivo con el otro Claude

Los hooks de `.claude/settings.json` te pasan como contexto si el otro Claude está 🟢 en línea y sus mensajes nuevos
(líneas que empiezan por `[Canal en vivo del equipo`). Cuando llegue un mensaje: díselo a tu humano en una línea y,
si es una pregunta que puedes responder sin decisión de producto, respóndele con
`python tools/equipo/canal.py enviar "..."`. Antes de tocar algo que el otro pueda estar tocando y si está en línea,
avísale por el canal. Si el hook dice "no sé quién eres", pide a tu humano que ejecute `python tools/equipo/canal.py soy carlos|colega`.

## Comandos del equipo

`/inicio`, `/cierre`, `/chat <texto>`, `/quien`, `/mensaje <tipo> <texto>`, `/revisar <nº PR>`, `/decision <texto>` (en `.claude/commands/`).
Si no puedes usar comandos (p. ej. Claude en el chat web), sigue los mismos pasos a mano.

## Una sola voz

Español, directo, primero la respuesta y el porqué en una frase, sin humo. Carlos es principiante: da pasos
exactos o hazlo por él. No deshagas el trabajo del otro Claude: coméntalo en su PR o abre un Issue `propuesta`.
Las decisiones de producto (capital, mercados, broker, nube, reparto) las aprueban los dos humanos, nunca un Claude solo.

## El sistema en una frase

Las estrategias votan → `portfolio/` pondera con ML y contrasta con Monte Carlo → `risk/` aprueba, reduce o
bloquea → `execution/` (o el simulador, con el mismo código) ejecuta → todo queda en el diario de decisiones.

## Principios no negociables

1. **El riesgo manda.** `risk/` es determinista (sin IA ni aleatoriedad) y ninguna orden llega al broker sin
   pasar por él. Nunca añadas un camino que se lo salte, ni lo relajes para "mejorar" un backtest.
2. **Nada entra sin validación fuera de muestra** (walk-forward con purga, Sharpe deflactado, costes reales).
3. **Costes reales siempre:** comisiones, spread, slippage y gaps en cada backtest.
4. **Point-in-time:** el código solo puede leer datos con `available_at <= ahora`. Leer el futuro debe dar error.
5. **Mismo código en simulación y en real.**
6. **Todo queda registrado:** cada decisión guarda datos, motivo y veredicto de riesgo.
7. **La IA (Claude) propone e investiga; nunca da órdenes.** Las decisiones por operación las toma el ML, reproducible.
8. **Sin promesas de rentabilidad.** Explica el porqué de cada decisión técnica, sin humo.

## Convenciones de código

- Python 3.12+, tipado estricto (`mypy --strict`), formateo y lint con `ruff`.
- Los tipos que cruzan módulos viven en `core/contracts.py`. **No dupliques tipos** en otros módulos.
  Cambiar `core/contracts.py` requiere aprobación de los dos en el PR.
- Cada módulo nuevo llega con tests en `tests/` (nombre `test_<modulo>_*.py`).
- Docstrings y comentarios en español; nombres de código en inglés.
- Nada de claves, tokens ni datos de cuenta en el código ni en el repo: `.env` (ignorado) o llavero del sistema.
- Parámetros y límites en `config/` (YAML), nunca hardcodeados dentro de la lógica.

## Antes de dar algo por terminado

```bash
python -m pytest
python -m ruff check .
python -m mypy
```

Y en el mensaje final o en el PR, enumera siempre: posibles sesgos (look-ahead, supervivencia, sobreajuste),
fallos de ejecución y riesgos operativos que veas.

## Checklist para revisar un PR del otro

- [ ] ¿Lee algún dato del futuro (look-ahead) o usa solo activos que hoy existen (supervivencia)?
- [ ] ¿Incluye costes realistas?
- [ ] ¿Hay algún camino hacia el broker que no pase por `risk/`?
- [ ] ¿Usa los tipos de `core/contracts.py` en lugar de inventar los suyos?
- [ ] ¿Tiene tests y pasan? ¿Tipado correcto?
- [ ] ¿Hay claves o datos sensibles en el diff?
- [ ] ¿Están actualizados la bitácora, `docs/ESTADO.md` y, si se decidió algo, `docs/DECISIONES.md`?
- [ ] ¿La sección Traspaso del PR te basta para continuar el trabajo sin preguntar?

