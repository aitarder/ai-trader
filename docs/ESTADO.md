# Estado del proyecto

> Se actualiza al **final de cada sesión de trabajo** (lo puede hacer vuestro Claude). Lo más reciente arriba.
> Es lo primero que lee cada uno al empezar: así sabéis qué ha hecho el otro sin preguntar.

## Fase actual: 0 → 1 (Cimientos)

### En curso
| Quién | Tarea | Rama | Estado |
| --- | --- | --- | --- |
| Carlos | `data/` ingesta point-in-time + tests | `claude/project-thread-qrjchg` (aportado por el colega) | Primera versión en PR, pendiente de revisión de Carlos |
| Colega | `risk/risk_engine.py` + tests | `feat/risk-engine` | Pendiente de empezar (tras leer `docs/CONTEXTO.md`) |

### Bloqueos / decisiones que hacen falta
- [ ] **Capital orientativo y pérdida máxima aceptable** → necesario para fijar los límites de `risk/`.
- [ ] Aprobar entre los dos `core/contracts.py` (llamada corta).
- [ ] Fuente de datos históricos para Fase 1 (propuesta: gratuita para empezar —yfinance / Stooq para acciones y ETF, CCXT para cripto— y IBKR más adelante).

### Hecho
- 2026-12-04 · Colega (con Claude): primera versión de `data/` (Fase 1) en PR para que Carlos la revise.
- 2026-12-04 · Carlos (con Claude): protocolo de comunicación entre los dos Claude, memoria común (`docs/CONTEXTO.md`) e intercambio de equipos (DECISIONES #15).
- 2026-12-04 · Carlos (con Claude): estructura del repo, contratos comunes, plantilla `BaseStrategy`, documentación, CI y reparto de trabajo.

El detalle de cada sesión va en `docs/equipo/BITACORA.md`.
