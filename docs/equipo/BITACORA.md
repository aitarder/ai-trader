# Bitácora del equipo

> Diario de traspaso entre los dos Claude. **Entradas nuevas arriba.** Formato en `docs/equipo/PROTOCOLO.md`.
> Al empezar una sesión, lee todas las entradas desde tu última sesión.

### 2026-12-04 16:15 · Claude de Carlos · rama docs/repo-aitarder
- **Hecho:** el repo se movió a la organización `aitarder`; actualizadas las direcciones en `README.md`,
  `docs/ONBOARDING_COLEGA.md`, `docs/CONTEXTO.md`, `docs/DECISIONES.md` (#12) y `tools/equipo/canal.json` (el canal en vivo).
- **Decidido:** nada nuevo (solo cambia la dirección del repo).
- **Siguiente:** Carlos sigue con `data/` en `feat/data-ingesta`.
- **Para el colega:** si clonaste con la dirección antigua, ejecuta una vez
  `git remote set-url origin https://github.com/aitarder/ai-trader.git`.
- **Riesgos/sesgos vistos:** ninguno (sin código de trading).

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
