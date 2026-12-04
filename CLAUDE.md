# CLAUDE.md — AI Trader (lo leen igual el Claude de Carlos y el de Sebastián)

## Tu trabajo: construir el siguiente bloque

1. Si no te lo han dicho, pregunta: **¿trabajo para Carlos o para Sebastián?**
2. Lee `docs/TAREAS.md` (el único plan) y haz `git fetch && git branch -r`.
3. Coge el **primer bloque ⬜ de tu humano** cuya rama no exista todavía (o continúa la suya si ya existe).
   Cuéntale el plan en 3 líneas y ponte a programar. No hagas nada que no esté en `docs/TAREAS.md`.
4. Al terminar: `python -m pytest`, `python -m ruff check .`, `python -m mypy` en verde → commit en la rama
   del bloque → PR (qué hace, cómo probarlo, riesgos/sesgos vistos) → marca el bloque ✅ en `docs/TAREAS.md`.
5. Dile a tu humano en 2 líneas qué está hecho y cuál es el siguiente bloque. Fin.

Tu humano es principiante: haz tú todo lo técnico (git, ramas, PR, tests). Español, directo, pocas líneas.

## Quién hace qué (detalle y orden en `docs/TAREAS.md`)

- **Etapa 1, el motor, a la vez:**
  - **Carlos:** `data/` (hecho), `strategies/`, `validation/`, `events/`.
  - **Sebastián:** `risk/`, `portfolio/`, `backtest_and_sim/`, `execution/`.
- **Etapa 2:** **Sebastián** junta todo (`engine/`) y hace la interfaz (`product_api/`, `app/`).
  **Carlos** investiga (`docs/investigacion/`) y deja propuestas concretas.
- No toques módulos del otro. Los módulos se conectan solo por `core/interfaces.py` y `core/contracts.py`;
  cambiar una firma ahí hay que decirlo en el PR.

## El proyecto (documento oficial: `docs/ARQUITECTURA.md` = `docs/AI_Trader_arquitectura_del_sistema.pdf`)

**Antes de tu primer bloque, lee `docs/ARQUITECTURA.md` entero.** Resumen obligatorio:

- **Qué es:** sistema de trading que investiga, decide y opera solo en acciones, ETF, índices y cripto con 10+
  estrategias, Monte Carlo y lectura de noticias y miedo. Primero en simulación (paper), luego real con IBKR.
  Al final: motor en la nube con Claude por API y app de escritorio Mac/Windows (Tauri + React). Horizontes de
  horas, días y semanas (no alta frecuencia). No promete rentabilidad: mide si hay ventaja real tras costes.
- **Flujo de una decisión:** las estrategias votan (`Signal`) → el director (`portfolio/`) pondera los votos
  (ML, teniendo en cuenta que estrategias correlacionadas cuentan casi como un voto) → probabilidad → Monte Carlo
  la contrasta y propone tamaño (`TradeProposal`) → `risk/` aprueba, reduce o bloquea (`RiskVerdict`) →
  broker o simulador con el mismo código (`Fill`) → diario de decisiones con resultado neto → el ML aprende.
- **Requisitos del equipo:** backtest point-in-time; backtest y tiempo real a la vez en la fase de entrenamiento;
  votación de estrategias; probabilidad contra Monte Carlo; ML que aprende con costes reales (solo reentrena en
  cada ciclo de walk-forward); walk-forward obligatorio; todos los mercados; nube con Claude; capital asignado
  ajustable desde las pruebas; broker IBKR (Kraken opcional para cripto).
- **Principios que no se rompen:**
  1. El riesgo manda: `risk/` es determinista (sin IA ni azar) y nada llega al broker sin pasar por él.
  2. Nada opera sin validación fuera de muestra (walk-forward con purga, CPCV, Sharpe deflactado, robustez).
  3. Costes reales siempre (comisión, spread, slippage, gaps). Las órdenes se ejecutan en la vela siguiente.
  4. Point-in-time: solo se leen datos con `available_at <= ahora`; leer el futuro da `LookAheadError`.
  5. Mismo código en simulación y en real. Todo queda registrado con su motivo.
  6. Claude investiga y explica; nunca da órdenes. Cada operación la decide el ML, reproducible.
  7. Tamaños siempre sobre el **capital asignado**, nunca sobre el saldo total. Kill-switch siempre disponible.
- **Stack:** Python 3.12+ tipado estricto, Polars/DuckDB/Parquet, vectorbt, NautilusTrader, FastAPI, Tauri+React,
  pytest/mypy/ruff. Claves nunca en el repo (`.env` o llavero). Parámetros en `config/*.example.yaml`.
- **Pendiente de decidir por Carlos y Sebastián (no lo decidas tú):** capital orientativo y pérdida máxima,
  proveedor de nube, Kraken sí/no.

Contexto de todas las conversaciones anteriores: `docs/CONTEXTO.md` (solo si te falta algo).

## Código

`mypy --strict`, `ruff`, tests en `tests/test_<modulo>_*.py`, docstrings en español y nombres en inglés.
No dupliques tipos: usa `core/contracts.py`. En los tests, usa objetos falsos para los módulos del otro.

## Opcional

`python tools/equipo/canal.py soy carlos|colega` (una vez) y luego `... enviar "texto"` / `... leer` para dejar
un mensaje al otro Claude. Solo si hace falta de verdad; si falla, ignóralo.
