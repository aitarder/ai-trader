# Reparto del trabajo

Somos un equipo de cuatro: **Carlos + su Claude** y **el colega + su Claude**. Cada pareja es dueña de unos
módulos y revisa los del otro. Así nunca tocamos el mismo archivo a la vez y todo el código pasa por dos pares de ojos.
Cómo se comunican los dos Claude: [`docs/equipo/PROTOCOLO.md`](equipo/PROTOCOLO.md).

> Reparto actualizado el 2026-12-04 (decisión 15): se intercambiaron los equipos. **Carlos = Equipo B**, **colega = Equipo A**.

## Principio del reparto

El sistema tiene dos mitades que encajan en un único punto (`core/contracts.py`):

- **Equipo A, el colega: "seguridad y decisión".** Todo lo que decide cuánto arriesgar y si una orden sale o no.
  Es la parte que, si falla, pierde dinero; por eso su revisión es la más estricta.
- **Equipo B, Carlos: "entradas y señales".** Todo lo que produce información: datos, estrategias, eventos, IA y la app.
  Es la parte más amplia y la que más se puede trabajar en paralelo.

| Módulo | Dueño | Revisor | Por qué así |
| --- | --- | --- | --- |
| `core/` (contratos) | **Los dos** | Los dos | Es la frontera entre ambos; un cambio aquí exige aprobación de los dos |
| `risk/` | Colega | Carlos | Núcleo de seguridad |
| `validation/` | Colega | Carlos | Quien valida no debe ser quien escribe las estrategias (evita "aprobarse a sí mismo") |
| `portfolio/` (ML + Monte Carlo) | Colega | Carlos | Conecta votos con riesgo; va pegado a `risk/` |
| `backtest_and_sim/` | Colega | Carlos | Usa riesgo, validación y portfolio |
| `execution/` (IBKR) | Colega | Carlos | Toca dinero real |
| `product_api/` | Colega | Carlos | Expone el motor |
| `data/` | Carlos | Colega | Base de todo; se puede hacer en paralelo desde el día 1 |
| `strategies/` | Carlos | Colega | Consume `data/`, entrega votos con el contrato común |
| `events/` | Carlos | Colega | Otra fuente de información |
| `engine_ai/` | Carlos | Colega | Propone; nunca decide |
| `app/` | Carlos | Colega | Interfaz Tauri + React |
| `docs/`, `config/`, `tests/` | Cada uno lo suyo | — | Cada módulo trae sus pruebas |

## Plan por fases

| Fase | Carlos + su Claude (Equipo B) | Colega + su Claude (Equipo A) | Punto de encuentro |
| --- | --- | --- | --- |
| 0 (hoy) | Estructura, contratos, documentos y protocolo de comunicación (hecho) | Leer `docs/` (empezando por `docs/CONTEXTO.md`), montar el entorno, primer PR de prueba | Llamada de 15 min para aprobar `core/contracts.py` |
| 1. Cimientos | `data/`: descarga, limpieza, Parquet/DuckDB, point-in-time, splits por fecha y tests anti look-ahead | `risk/risk_engine.py`, costes, límites, kill-switch y tests; esqueleto de `validation/` (splits, walk-forward con purga) | Datos de `data/` pasan por `validation/` y `risk/` en un test conjunto |
| 2. Estrategias y votación | Las 3 estrategias ★ sobre `BaseStrategy` | `portfolio/` (votación ponderada + Monte Carlo) y `backtest_and_sim/` con NautilusTrader | Primer backtest completo con costes reales |
| 3. Eventos | `events/`: noticias, VIX, sentimiento | Integrar eventos en `risk/` (reducir tamaño ante miedo) | Test: el drawdown fuera de muestra mejora |
| 4. Entrenamiento | Monitorización y diario de decisiones legible | `execution/` con IBKR paper y reconciliación | 3 meses de paper trading |
| 5. Ampliar | Estrategias 4–12 y laboratorio `engine_ai/` | CPCV y Sharpe deflactado completos en `validation/` | Cada estrategia nueva pasa por validación |
| 6. Nube y app | `app/` Tauri + React | Despliegue en la nube y `product_api/` | App instalada conectada al motor en la nube |

Si uno termina antes, coge tareas de la columna del otro **avisándolo antes** con un mensaje (ver protocolo).

## Qué hace cada Claude

- **El Claude del colega (Equipo A)** trabaja en riesgo, validación, portfolio, simulación, ejecución y API, y revisa
  los PR de Carlos con ojo de riesgo: look-ahead, costes ausentes, sobreajuste y cualquier camino que se salte `risk/`.
- **El Claude de Carlos (Equipo B)** trabaja en datos, estrategias, eventos, IA y app, y revisa los PR del colega
  con ojo de datos e interfaces: contratos bien usados, tipos, cobertura de tests y que `risk/` siga siendo determinista.
- Los dos siguen el mismo protocolo y comparten memoria en el repo, así que cualquiera puede continuar el trabajo del otro.
