# AI Trader

Plataforma de investigación y trading con 10+ estrategias, votación ponderada, Monte Carlo y un núcleo de riesgo
determinista que tiene la última palabra. Proyecto de Carlos y Sebastián. No promete rentabilidad: mide si hay
ventaja real después de costes.

| Para… | Mira |
| --- | --- |
| **Descargarlo y usarlo (cualquiera)** | [`EMPEZAR_AQUI.md`](EMPEZAR_AQUI.md) |
| **Empezar a trabajar (los dos)** | [`docs/EMPEZAR.md`](docs/EMPEZAR.md) |
| Qué construye cada uno y en qué orden | [`docs/TAREAS.md`](docs/TAREAS.md) |
| Cómo funciona el sistema (documento oficial) | [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md) · [PDF](docs/AI_Trader_arquitectura_del_sistema.pdf) |
| Reglas para los Claude | [`CLAUDE.md`](CLAUDE.md) |
| Decisiones tomadas | [`docs/DECISIONES.md`](docs/DECISIONES.md) |
| Historia de todo lo hablado | [`docs/CONTEXTO.md`](docs/CONTEXTO.md) |

## Estructura

```text
core/             contratos e interfaces comunes (cómo encajan los módulos)
data/             datos point-in-time                 · Carlos   ✅
strategies/       estrategias (BaseStrategy)          · Carlos
validation/       walk-forward, métricas, Sharpe defl. · Carlos
events/           miedo, noticias, eventos            · Carlos
risk/             motor de riesgo determinista        · Sebastián
portfolio/        votación + Monte Carlo              · Sebastián
backtest_and_sim/ simulador                           · Sebastián
execution/        IBKR (paper y real)                 · Sebastián
engine/           integración de todo el motor        · Sebastián
product_api/      API local para la app               · Sebastián
app/              app de escritorio Tauri + React     · Sebastián
engine_ai/        laboratorio de IA (fase 5)          · Carlos
servidor/         motor + IB Gateway en la nube (Docker) · Sebastián · guía: servidor/GUIA_SERVIDOR.md
docs/investigacion/ investigación                     · Carlos
```
