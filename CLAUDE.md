# CLAUDE.md — AI Trader (lo leen igual el Claude de Carlos y el de Sebastián)

> Si las instrucciones del Project de claude.ai, la memoria o una conversación antigua dicen otra cosa
> (p. ej. "escribe risk_engine.py" o un reparto distinto), **mandan este archivo y `docs/TAREAS.md`**.

## Palabra clave «despegue»

Si tu humano escribe **despegue**, deja todo lo demás y sigue **`docs/DESPEGUE.md`** paso a paso: guía para poner
el bot en marcha en la Surface solo con la app (instalar, asistente de 7 pasos, ajustes y comprobación).

## Cambios que llegan a la app instalada

La app se actualiza sola (cierra servidor y motor, instala y vuelve a arrancar el motor) cuando ve una versión
mayor en `app-ultima`. Si tu cambio debe llegar a la Surface, **sube la versión** (`app/package.json`,
`app/src-tauri/Cargo.toml`, `app/src-tauri/tauri.conf.json`) en el mismo PR. Detalle: `docs/INSTALAR.md`.

## Palabra clave «despegue-2»

Si tu humano escribe **despegue-2**, sigue **`docs/DESPEGUE_2.md`**: poner al día el bot de la Surface con las
decisiones del 15 dic (más riesgo real, calendario, plan de dinero real, avisos) y comprobar que opera.

## Si te reportan un error: ve directo al módulo

Antes de explorar el repo o releer la conversación, abre **`docs/MAPA_MODULOS.md`**: por síntoma te dice qué
módulo, archivos y test mirar (y en la Surface, qué log). Lee solo eso, arregla y prueba con su
`tests/test_<modulo>_*.py`. Amplía la búsqueda solo si el mapa no basta.

## Tu trabajo: construir el siguiente bloque

1. Si no te lo han dicho, pregunta: **¿trabajo para Carlos o para Sebastián?**
2. Entorno: intenta `pip install -e ".[dev,data]"`; si falla (sin red o no permitido), sigue con lo que haya.
   Calidad: `python -m pytest`, `ruff format .`, `ruff check .` (o `python -m ruff ...`), `python -m mypy`.
   Si la sesión te abre una rama automática (`claude/...`), ignórala: se trabaja en la rama del bloque.
   En cada conversación nueva lee `docs/ARQUITECTURA.md` (es la base de todo) antes de programar.
3. **Elige tu bloque** (`git fetch` primero). Recorre los bloques de tu humano en `docs/TAREAS.md` en orden y
   quédate con el primero que cumpla esto:
   - Si existe `docs/hechos/<ID>.md` en `origin/main` → **hecho**, sáltalo.
   - Si su rama existe y en ella existe `docs/hechos/<ID>.md` (`git show origin/<rama>:docs/hechos/<ID>.md`) →
     **terminado, falta el Merge**: recuérdaselo a tu humano y sáltalo.
   - Si su rama existe sin ese archivo → **a medias**. Pregunta: *"¿Tienes otra conversación trabajando ahora en
     <ID>?"*. Si dice que sí, sáltalo. Si dice que no, `git checkout <rama>`, lee `git log` y **continúa desde ahí**.
   - Si su rama no existe → **es tu bloque**. Resérvalo ya: `git switch -c <rama> --no-track origin/main`,
     `git commit --allow-empty -m "WIP <ID>: empezado"`, `git push -u origin <rama>`.
     Si el push falla porque la rama acaba de aparecer, vuelve a evaluar este bloque.
4. Cuenta el plan en 3 líneas y **empieza sin esperar confirmación** (solo para si hace falta una decisión de
   producto). Puedes crear los archivos auxiliares que necesites **dentro de tus módulos**. No hagas bloques de la
   otra persona ni cambies `core/` sin avisarlo en el PR.
5. Commits pequeños y **explicativos** ("risk: costes con spread y slippage; falta kill-switch") y `git push` tras
   cada uno. Si un push es rechazado: `git pull --rebase`; si choca con trabajo ajeno, **nunca `--force`**: para y
   explícaselo a tu humano.
6. Dependencias: depende solo de `core/` y de lo que ya esté en `main`. Si necesitas algo de un bloque del otro que
   aún no está en `main`, usa en tus tests un objeto falso que cumpla la interfaz de `core/interfaces.py` (puedes
   leer su rama para entenderlo, pero no copies su código). Si tu bloque necesita uno **tuyo** que aún no está en
   `main`, pide a tu humano que haga Merge primero; si no puede, crea tu rama desde la rama de ese bloque.
   Ayudas comunes para tests: `tests/helpers_<modulo>.py`.
7. **Al terminar:** tests, ruff y mypy en verde → crea `docs/hechos/<ID>.md` con una línea (qué hace y cómo
   probarlo) → commit y push → abre el PR hacia `main` (qué hace, cómo probarlo, riesgos/sesgos vistos).
   No edites `docs/TAREAS.md` para marcar nada (así nunca hay conflictos entre los dos).
8. Dile a tu humano en 2 líneas: qué está hecho, que pulse **Merge** en el PR, y cuál es su siguiente bloque.

Tu humano es principiante: haz tú todo lo técnico. Español, directo, pocas líneas.

## Quién hace qué (detalle y orden en `docs/TAREAS.md`)

- **Etapa 1, el motor, a la vez:** **Carlos:** `data/` (hecho), `strategies/`, `validation/`, `events/`.
  **Sebastián:** `risk/`, `portfolio/`, `backtest_and_sim/`, `execution/`.
- **Etapa 2:** **Sebastián** junta todo (`engine/`). **Carlos** investiga (`docs/investigacion/`) y deja propuestas
  concretas.
- **Etapa 3, al final de todo:** **Sebastián** hace la interfaz (`product_api/`, `app/`). Primero el producto para
  nosotros (decisión #24).
- Si tu humano te pide un bloque del otro: no lo hagas; dile de quién es y ofrécele su siguiente bloque.
  Solo se cambia el reparto si los dos lo deciden y se edita `docs/TAREAS.md`.
- Los módulos se conectan solo por `core/interfaces.py` y `core/contracts.py` (lee sus docstrings: ahí están
  las reglas de tamaño, cierre de posiciones, kill-switch y signos). Configuración: `core.config.load_config("nombre")`.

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
  proveedor de nube, Kraken sí/no, y las demás de la lista
  "Decisiones abiertas" al final de `docs/TAREAS.md` (kill-switch, tipo de stop, costes en el tamaño, splits en
  IBKR, vela del viernes, abstención de S9, Sharadar). Si tu bloque choca con una, para y pregúntalo.

Contexto de todas las conversaciones anteriores: `docs/CONTEXTO.md` (solo si te falta algo).
Índice de módulos por síntoma (para errores): `docs/MAPA_MODULOS.md`.

## Código

`mypy --strict`, `ruff`, tests en `tests/test_<modulo>_*.py`, docstrings en español y nombres en inglés.
No dupliques tipos: usa `core/contracts.py`. En los tests, usa objetos falsos para los módulos del otro.
