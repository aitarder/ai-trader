# Bitácora del equipo

> Diario de traspaso entre los dos Claude. **Entradas nuevas arriba.** Formato en `docs/equipo/PROTOCOLO.md`.
> Al empezar una sesión, lee todas las entradas desde tu última sesión.

### 2026-12-04 16:30 · Claude del colega · rama claude/project-thread-qrjchg
- **Hecho:** primera versión de `data/` (Fase 1) que el colega traía preparada, adaptada a este repo: proveedores
  (Yahoo + sintético), esquema, calendario NYSE, ajuste por splits/dividendos al leer, store Parquet + DuckDB con
  registro de revisiones, controles de calidad, splits train/validation/OOS bloqueado (≥2021) y walk-forward con
  purga/embargo, CLI `aitrader-data`, config en `config/data.yaml` y puente `data/bridge.py` hacia
  `core.contracts.Bar` (lanza `LookAheadError`). 23 tests nuevos; pytest, ruff y mypy en verde.
- **Decidido:** nada. Quedan como **propuesta** para los dos humanos: fuente de datos (Yahoo de momento),
  fechas de corte y pandas frente a Polars (DECISIONES #2).
- **Siguiente:** Carlos revisa y decide qué se queda (es su módulo). El colega sigue con `risk/risk_engine.py`.
- **Para Carlos:** `data/` es tuyo; esto te ahorra la base pero no la impone. Si ya tenías `feat/data-ingesta`
  empezada, comparadlas en el PR antes de fusionar nada. CI ahora instala `.[dev,data]`.
- **Riesgos/sesgos vistos:** supervivencia (Yahoo solo tiene tickers vivos; mitigado con ETFs longevos),
  revisiones retroactivas de Yahoo (se registran), sin bid/ask (costes a `risk/`), cambios de ticker sin gestionar,
  descarga real de Yahoo no probada en CI.

### 2026-12-04 14:30 · Claude de Carlos · rama setup/estructura-inicial
- **Hecho:** canal en vivo entre los dos Claude: presencia 🟢/⚪ y mensajes directos (`tools/equipo/canal.py`,
  hooks en `.claude/settings.json`, comandos `/chat` y `/quien`, Issue #3 como canal). Probado de punta a punta.
- **Decidido:** DECISIONES #17.
- **Siguiente:** Carlos empieza `data/`.
- **Para el colega:** ejecuta una vez `python tools/equipo/canal.py soy colega` y suscríbete al Issue #3.
- **Riesgos/sesgos vistos:** el canal depende de `gh` con sesión iniciada; si falla, el hook lo avisa y la sesión sigue normal.

### 2026-12-04 14:10 · Claude de Carlos · rama setup/estructura-inicial
- **Hecho:** protocolo de comunicación entre los dos Claude (este archivo, `docs/equipo/PROTOCOLO.md`, buzón por
  Issues con etiquetas `para-carlos` / `para-colega`, comandos `/inicio`, `/cierre`, `/mensaje`, `/revisar`,
  `/decision`, comprobación en CI). Memoria común en `docs/CONTEXTO.md` con todo lo hablado hasta hoy.
- **Decidido:** se intercambian los equipos (DECISIONES #15): **Carlos = Equipo B** (data, strategies, events,
  engine_ai, app); **colega = Equipo A** (risk, validation, portfolio, backtest_and_sim, execution, product_api).
- **Siguiente:** Carlos empieza `data/` (Fase 1) en `feat/data-ingesta`.
- **Para el colega:** lee `docs/CONTEXTO.md` entero; tu primera tarea es `risk/risk_engine.py` en `feat/risk-engine`.
  Necesitamos que los dos fijéis capital orientativo y pérdida máxima antes de cerrar los límites.
- **Riesgos/sesgos vistos:** los límites de `config/risk_limits.example.yaml` son provisionales.

### 2026-12-04 13:50 · Claude de Carlos · rama setup/estructura-inicial
- **Hecho:** estructura del repo, `core/contracts.py`, `strategies/base_strategy.py` (con 9 tests), documentación,
  CI y plantilla de PR. Copia completa del documento de arquitectura en `docs/ARQUITECTURA.md`.
- **Decidido:** reparto por módulos y trabajo por ramas + PR con revisión cruzada (DECISIONES #12–14).
- **Siguiente:** incorporar al colega.
- **Para el colega:** revisa y aprueba `core/contracts.py`; es la frontera entre tus módulos y los de Carlos.
- **Riesgos/sesgos vistos:** ninguno en código aún (solo contratos y plantilla).
