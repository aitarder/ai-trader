# CLAUDE.md — AI Trader (lo leen igual el Claude de Carlos y el de Sebastián)

> Si las instrucciones del Project de claude.ai, la memoria o una conversación antigua dicen otra cosa
> (p. ej. "escribe risk_engine.py" o un reparto distinto), **mandan este archivo y `docs/TAREAS.md`**.

## Tu trabajo: construir el siguiente bloque

1. Si no te lo han dicho, pregunta: **¿trabajo para Carlos o para Sebastián?**
2. Prepara el entorno sin pedir nada al humano: `pip install -e ".[dev,data]"` (si no hay red, sigue con lo
   que haya). Comandos de calidad: `python -m pytest`, `ruff check .` (o `python -m ruff check .`), `python -m mypy`.
3. `git fetch` y lee `docs/TAREAS.md` (el único plan). Tu bloque es **el primero de tu humano que no esté ✅**.
4. Mira si su rama (columna "Rama") ya existe con `git branch -r`:
   - **No existe** → créala y **resérvala ya**: `git checkout -b <rama>`, `git commit --allow-empty -m "WIP <bloque>: empezado"`,
     `git push -u origin <rama>`. Si el push falla porque la rama ya apareció, ve al caso siguiente.
   - **Ya existe** → es trabajo de tu humano empezado en otra conversación. Pregúntale: *"¿Tienes otra conversación
     trabajando ahora en <bloque>?"*. Si dice que sí, **no la toques** y pasa a su siguiente bloque. Si dice que no,
     haz `git checkout <rama>`, lee `git log` y **continúa desde ahí** (nunca empieces de cero).
5. Cuenta el plan en 3 líneas y programa. Puedes crear los archivos auxiliares que necesites **dentro de tus
   módulos**. No hagas bloques de la otra persona ni cambies `core/` sin avisarlo en el PR.
6. Haz commits pequeños y **explicativos** ("risk: costes con spread y slippage; falta kill-switch"), y `git push`
   tras cada uno. Si un push es rechazado: `git pull --rebase`; si hay conflicto con trabajo ajeno, **no fuerces**
   (`--force` prohibido): para y explícaselo a tu humano.
7. Al terminar el bloque: tests, ruff y mypy en verde → en la **misma rama** cambia su casilla a ✅ en
   `docs/TAREAS.md` (solo tu fila) → commit y push → abre el PR (qué hace, cómo probarlo, riesgos/sesgos).
8. Dile a tu humano en 2 líneas: qué está hecho, que pulse **Merge** en el PR, y cuál es su siguiente bloque.

Tu humano es principiante: haz tú todo lo técnico. Español, directo, pocas líneas.

## Quién hace qué (detalle y orden en `docs/TAREAS.md`)

- **Etapa 1, el motor, a la vez:** **Carlos:** `data/` (hecho), `strategies/`, `validation/`, `events/`.
  **Sebastián:** `risk/`, `portfolio/`, `backtest_and_sim/`, `execution/`.
- **Etapa 2:** **Sebastián** junta todo (`engine/`) y hace la interfaz (`product_api/`, `app/`).
  **Carlos** investiga (`docs/investigacion/`) y deja propuestas concretas.
- Si tu humano te pide un bloque del otro: no lo hagas; dile de quién es y ofrécele su siguiente bloque.
  Solo se cambia el reparto si los dos lo deciden y se edita `docs/TAREAS.md`.
- Los módulos se conectan solo por `core/interfaces.py` y `core/contracts.py` (lee sus docstrings: ahí están
  las reglas de tamaño, cierre de posiciones, kill-switch y signos).

## El proyecto (documento oficial: `docs/ARQUITECTURA.md` = `docs/AI_Trader_arquitectura_del_sistema.pdf`)

**Antes de tu primer bloque, lee `docs/ARQUITECTURA.md` entero.** Resumen obligatorio:

- **Qué es:** sistema de trading que investiga, decide y opera solo en acciones, ETF, índices y cripto con 10+
  estrategias, Monte Carlo y lectura de noticias y miedo. Primero en simulación (paper), luego real con IBKR.
  Al final: motor en la nube con Claude por API y app de escritorio Mac/Windows (Tauri + React). Horizontes de
  horas, días y semanas (no alta frecuencia). No promete rentabilidad: mide si hay ventaja real tras costes.
- **Flujo de una decisión:** las estrategias votan (`Signal`) → el director (`portfolio/`) pondera los votos
  (ML, teniendo en cuenta que estrategias correlacionadas cuentan casi como un voto) → probabilidad → Monte Carlo
  la contrasta y propone riesgo y stop (`TradeProposal`) → `risk/` aprueba, reduce o bloquea (`RiskVerdict`) →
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
  pytest/mypy/ruff. En la Etapa 1 basta Python puro + lo que ya está en `pyproject.toml`. Claves nunca en el repo
  (`.env` o llavero). Parámetros en `config/*.example.yaml`.
- **Pendiente de decidir por Carlos y Sebastián (no lo decidas tú):** capital orientativo y pérdida máxima,
  si se permiten cortos (hoy `allow_short: false`), proveedor de nube, Kraken sí/no.

Contexto de todas las conversaciones anteriores: `docs/CONTEXTO.md` (solo si te falta algo).

## Código

`mypy --strict`, `ruff`, tests en `tests/test_<modulo>_*.py`, docstrings en español y nombres en inglés.
No dupliques tipos: usa `core/contracts.py`. En los tests, usa objetos falsos para los módulos del otro.
