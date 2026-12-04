# Reparto del trabajo

Somos un equipo de cuatro: **Carlos + su Claude** y **el colega + su Claude**. Cada pareja es dueña de unos
módulos y revisa los del otro. Así nunca tocamos el mismo archivo a la vez y todo el código pasa por dos pares de ojos.

## Principio del reparto

El sistema tiene dos mitades que encajan en un único punto (`core/contracts.py`):

- **Equipo A, Carlos: "seguridad y decisión".** Todo lo que decide cuánto arriesgar y si una orden sale o no.
  Es la parte que, si falla, pierde dinero; por eso la lleva quien coordina el proyecto.
- **Equipo B, el colega: "entradas y señales".** Todo lo que produce información: datos, estrategias, eventos e IA.
  Es la parte más amplia y la que más se puede trabajar en paralelo.

| Módulo | Dueño | Revisor | Por qué así |
| --- | --- | --- | --- |
| `core/` (contratos) | **Los dos** | Los dos | Es la frontera entre ambos; un cambio aquí exige aprobación de los dos |
| `risk/` | Carlos | Colega | Núcleo de seguridad |
| `validation/` | Carlos | Colega | Quien valida no debe ser quien escribe las estrategias (evita "aprobarse a sí mismo") |
| `portfolio/` (ML + Monte Carlo) | Carlos | Colega | Conecta votos con riesgo; va pegado a `risk/` |
| `backtest_and_sim/` | Carlos | Colega | Usa riesgo, validación y portfolio |
| `execution/` (IBKR) | Carlos | Colega | Toca dinero real |
| `data/` | Colega | Carlos | Base de todo; se puede hacer en paralelo desde el día 1 |
| `strategies/` | Colega | Carlos | Consume `data/`, entrega votos con el contrato común |
| `events/` | Colega | Carlos | Otra fuente de información |
| `engine_ai/` | Colega | Carlos | Propone; nunca decide |
| `product_api/` | Carlos | Colega | Expone el motor |
| `app/` | Colega | Carlos | Interfaz Tauri + React |
| `docs/`, `config/`, `tests/` | Cada uno lo suyo | — | Cada módulo trae sus pruebas |

## Plan por fases

| Fase | Carlos + su Claude | Colega + su Claude | Punto de encuentro |
| --- | --- | --- | --- |
| 0 (hoy) | Estructura, contratos y documentos (hecho) | Leer `docs/`, montar el entorno, hacer su primer PR de prueba | Llamada de 15 min para aprobar `core/contracts.py` |
| 1. Cimientos | `risk/risk_engine.py`, costes, límites, kill-switch y tests; esqueleto de `validation/` (splits, walk-forward con purga) | `data/`: descarga, limpieza, Parquet/DuckDB, point-in-time, splits por fecha y tests anti look-ahead | Datos de `data/` pasan por `validation/` y `risk/` en un test conjunto |
| 2. Estrategias y votación | `portfolio/` (votación ponderada + Monte Carlo) y `backtest_and_sim/` con NautilusTrader | Las 3 estrategias ★ sobre `BaseStrategy` | Primer backtest completo con costes reales |
| 3. Eventos | Integrar eventos en `risk/` (reducir tamaño ante miedo) | `events/`: noticias, VIX, sentimiento | Test: el drawdown fuera de muestra mejora |
| 4. Entrenamiento | `execution/` con IBKR paper y reconciliación | Monitorización y diario de decisiones legible | 3 meses de paper trading |
| 5. Ampliar | CPCV y Sharpe deflactado completos en `validation/` | Estrategias 4–12 y laboratorio `engine_ai/` | Cada estrategia nueva pasa por validación |
| 6. Nube y app | Despliegue en la nube y `product_api/` | `app/` Tauri + React | App instalada conectada al motor en la nube |

Si uno termina antes, coge tareas de la columna del otro **avisando en `docs/ESTADO.md`** antes de empezar.

## Qué hace cada Claude

- **El Claude de Carlos** trabaja en los módulos de Carlos y revisa los PR del colega con ojo de riesgo:
  look-ahead, costes ausentes, sobreajuste y cualquier camino que se salte `risk/`.
- **El Claude del colega** trabaja en los módulos del colega y revisa los PR de Carlos con ojo de datos y
  estrategias: interfaces mal usadas, tipos, cobertura de tests.
- Los dos leen `CLAUDE.md` automáticamente (Claude Code) y `docs/ESTADO.md` al empezar cada sesión.
