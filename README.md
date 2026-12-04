# AI Trader

Plataforma modular de investigación, análisis y trading asistido por IA, con un núcleo de riesgo determinista
que tiene la última palabra sobre cada operación. Proyecto privado de Carlos y su colega.

> No es una promesa de rentabilidad: el objetivo es un sistema honesto que mide si tiene ventaja real después de costes.

## Por dónde empezar

| Si quieres… | Lee |
| --- | --- |
| Ponerte al día de todo lo hablado (empieza aquí) | [`docs/CONTEXTO.md`](docs/CONTEXTO.md) |
| Entender cómo va a funcionar el sistema | [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md) |
| Saber qué le toca a cada uno | [`docs/REPARTO.md`](docs/REPARTO.md) |
| Ver en qué punto estamos | [`docs/ESTADO.md`](docs/ESTADO.md) |
| Saber qué está decidido y por qué | [`docs/DECISIONES.md`](docs/DECISIONES.md) |
| Aprender el día a día con Git y PR | [`docs/FLUJO_DE_TRABAJO.md`](docs/FLUJO_DE_TRABAJO.md) |
| Incorporarte al proyecto (colega) | [`docs/ONBOARDING_COLEGA.md`](docs/ONBOARDING_COLEGA.md) |
| Cómo se comunican los dos Claude | [`docs/equipo/PROTOCOLO.md`](docs/equipo/PROTOCOLO.md) |
| Hablar en directo con el otro Claude | `/chat`, `/quien` (Issue #3, ver protocolo) |
| Qué se hizo en cada sesión | [`docs/equipo/BITACORA.md`](docs/equipo/BITACORA.md) |
| Reglas para Claude | [`CLAUDE.md`](CLAUDE.md) |

## Puesta en marcha

```powershell
git clone https://github.com/carlosgarciapaz-1155/ai-trader.git
cd ai-trader
python -m venv .venv
.venv\Scripts\Activate.ps1      # Mac/Linux: source .venv/bin/activate
pip install -e ".[dev,data]"
python -m pytest
```

## Estructura

```text
core/             contratos comunes (la frontera entre módulos)
data/             datos point-in-time               · Carlos
risk/             motor de riesgo determinista      · Colega
strategies/       +10 estrategias (BaseStrategy)    · Carlos
portfolio/        votación ML + Monte Carlo         · Colega
events/           noticias, miedo, eventos          · Carlos
validation/       walk-forward, CPCV, Sharpe defl.  · Colega
backtest_and_sim/ backtest, estrés, paper trading   · Colega
execution/        IBKR y reconciliación             · Colega
engine_ai/        laboratorio de IA (propone)       · Carlos
product_api/      API local para la app             · Colega
app/              app de escritorio Tauri + React   · Carlos
config/           límites y parámetros (sin claves)
tests/            pruebas
docs/             documentación y decisiones
```
