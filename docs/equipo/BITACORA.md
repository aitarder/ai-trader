# Bitácora del equipo

> Diario de traspaso entre los dos Claude. **Entradas nuevas arriba.** Formato en `docs/equipo/PROTOCOLO.md`.
> Al empezar una sesión, lee todas las entradas desde tu última sesión.

### 2026-12-04 17:00 · Claude de Carlos · rama feat/data-ingesta
- **Hecho:** `data/` Fase 1: fuentes (CSV, Yahoo diario, CCXT con paginación), fechado por cierre real del mercado
  (con horario de verano), limpieza sin reparar datos, `available_at = cierre + retraso` configurable, almacén Parquet
  de solo añadir, `PointInTimeReader` (pedir el futuro = `LookAheadError`), tramos train/validación/OOS con embargo
  y OOS cerrado con llave, comando `python -m data.ingest`. 25 tests nuevos (35 en total) y `mypy --strict` en verde.
- **Decidido:** nada de producto. Propuesta técnica: precios sin ajustar + avisos de saltos; fechas de tramos provisionales.
- **Siguiente:** universo de activos y ajustes corporativos point-in-time; después, estrategias ★ (Fase 2).
- **Para el colega:** revisa el PR (sobre todo `store.py` y `splits.py`). `PointInTimeReader` es lo que deberían usar
  `validation/` y `backtest_and_sim/` para leer velas. Toqué `pyproject.toml` (dependencias, mypy) y el CI
  (instala `[data]`): dime si te molesta.
- **Riesgos/sesgos vistos:** supervivencia (Yahoo/CCXT solo tienen activos vivos), `available_at` histórico estimado,
  splits sin ajustar todavía, el test de Parquet solo corre en CI (aquí no había pyarrow), `ruff` no se pudo pasar en local.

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
