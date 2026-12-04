# Estado del proyecto

> Se actualiza al **final de cada sesión de trabajo** (lo puede hacer vuestro Claude). Lo más reciente arriba.
> Es lo primero que lee cada uno al empezar: así sabéis qué ha hecho el otro sin preguntar.

## Fase actual: 0 → 1 (Cimientos)

### En curso
| Quién | Tarea | Rama | Estado |
| --- | --- | --- | --- |
| Carlos | `risk/risk_engine.py` + tests | `feat/risk-engine` | Pendiente de empezar |
| Colega | `data/` ingesta point-in-time + tests | `feat/data-ingesta` | Pendiente de empezar |

### Bloqueos / decisiones que hacen falta
- [ ] **Capital orientativo y pérdida máxima aceptable** → necesario para fijar los límites de `risk/`.
- [ ] Aprobar entre los dos `core/contracts.py` (llamada corta).
- [ ] Fuente de datos históricos para Fase 1 (propuesta: gratuita para empezar —yfinance / Stooq para acciones y ETF, CCXT para cripto— y IBKR más adelante).

### Hecho
- 2026-12-04 · Carlos (con Claude): estructura del repo, contratos comunes, plantilla `BaseStrategy`, documentación, CI y reparto de trabajo.

## Registro de sesiones

<!-- Plantilla — copiad esto arriba del todo en cada sesión:
### AAAA-MM-DD · Nombre
- Hecho:
- Siguiente:
- Bloqueos / dudas para el otro:
-->
