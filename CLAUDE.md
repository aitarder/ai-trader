# CLAUDE.md — reglas del proyecto AI Trader

Este archivo lo leen automáticamente los Claude de los dos miembros del equipo (Carlos y su colega).
Es la fuente de verdad sobre **cómo** trabajar en este repo. El **qué** está en `docs/ARQUITECTURA.md`.

## Al empezar cada sesión

1. Lee `docs/ESTADO.md` (qué está en curso y qué hizo el otro) y, si hace falta, `docs/DECISIONES.md`.
2. Pregunta o deduce quién eres ayudando: **Carlos (Equipo A)** o **el colega (Equipo B)**, y trabaja solo
   en sus módulos según `docs/REPARTO.md`. Si una tarea exige tocar módulos del otro, dilo antes de hacerlo.
3. Trabaja siempre en una rama (`feat/...`, `fix/...`, `docs/...`), nunca en `main`.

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
- [ ] ¿Está actualizado `docs/ESTADO.md` (y `docs/DECISIONES.md` si se decidió algo)?

## Al terminar la sesión

Actualiza `docs/ESTADO.md` con: qué se hizo, qué sigue y qué necesita el otro miembro del equipo.
