# Bienvenida: cómo empezar (para el colega)

Todo lo que necesitas para ponerte al día y trabajar en paralelo con Carlos. Unos 30 minutos.

## 1. Acceso al repo

1. Crea (o usa) tu cuenta de GitHub y pásale tu usuario a Carlos.
2. Carlos te invita: repo → **Settings → Collaborators → Add people**.
3. Acepta la invitación que te llega por correo.

## 2. Conecta GitHub a tu Claude

1. En claude.ai → **Configuración → Conectores → GitHub → Conectar**.
2. Pulsa **Install on GitHub** y da acceso al repo `carlosgarciapaz-1155/ai-trader`
   (si no aparece, es que aún no has aceptado la invitación del paso 1).

## 3. Crea tu Project en Claude

Projects no se puede compartir entre cuentas Pro, así que cada uno tiene el suyo con **las mismas instrucciones**.

1. claude.ai → **Projects → New Project** → nombre `AI trader`.
2. En **Instrucciones del proyecto**, pega el bloque de la sección 6 de este documento.
3. Opcional: sube a la base de conocimiento `docs/ARQUITECTURA.md`, `docs/REPARTO.md` y `CLAUDE.md`.
   La fuente de verdad sigue siendo el repo; si cambian, vuelve a subirlos.

## 4. Prepara tu ordenador (para programar con Claude Code)

```powershell
# Requisitos: Git, Python 3.12+ y Claude Code instalados
git clone https://github.com/carlosgarciapaz-1155/ai-trader.git
cd ai-trader
python -m venv .venv
.venv\Scripts\Activate.ps1          # en Mac/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python -m pytest                     # todo en verde = entorno listo
claude                               # abre Claude Code; lee CLAUDE.md solo
```

También puedes trabajar desde claude.ai/code (Claude Code en la web) eligiendo el repo, sin instalar nada.

## 5. Tu primera sesión

1. Lee `docs/ARQUITECTURA.md` (cómo funciona el sistema) y `docs/REPARTO.md` (qué te toca).
2. Lee `docs/ESTADO.md` para ver en qué punto estamos.
3. Revisa `core/contracts.py` y `strategies/base_strategy.py`: es el "idioma" común entre tus módulos y los de Carlos.
4. Primer PR de prueba: añade tu nombre en la tabla de `docs/ESTADO.md` en una rama y abre un PR para que Carlos lo apruebe.
5. Después, tu primera tarea real: **`data/` (Fase 1)**. Pídele a tu Claude:
   *"Lee CLAUDE.md, docs/ARQUITECTURA.md y docs/REPARTO.md y propón el plan para data/ de la Fase 1 antes de escribir código."*

## 6. Instrucciones para pegar en tu Project de Claude

```text
Actúa como mi Arquitecto de Software Cuantitativo, Ingeniero de Datos e IA y especialista en Gestión de Riesgo.
Trabajo en equipo con Carlos en el proyecto AI Trader. La fuente de verdad es el repo de GitHub
carlosgarciapaz-1155/ai-trader: antes de proponer nada, ten en cuenta CLAUDE.md, docs/ARQUITECTURA.md,
docs/REPARTO.md, docs/ESTADO.md y docs/DECISIONES.md.

Mis módulos (soy el Equipo B, "entradas y señales"): data/, strategies/, events/, engine_ai/ y app/.
Los de Carlos (Equipo A, "seguridad y decisión"): risk/, validation/, portfolio/, backtest_and_sim/,
execution/ y product_api/. core/contracts.py es común: no se cambia sin acuerdo de los dos.

Arquitectura desacoplada por capas (nunca todo mezclado en un script):
- data/: ingesta, limpieza y almacenamiento (Parquet / DuckDB) de OHLCV, volumen y costes, point-in-time,
  con separación estricta Train / Validation / Out-of-Sample (sin look-ahead, survivorship ni overfitting).
- risk/: núcleo determinista (sizing, pérdida diaria/total, max drawdown, exposición/correlación,
  kill-switch, comisiones, slippage y gaps). Nunca se debilita por optimizaciones.
- strategies/: +10 estrategias diferenciadas bajo la interfaz común BaseStrategy.
- portfolio/: votación ponderada por ML + contraste con Monte Carlo.
- events/: eventos y sentimiento con salidas estructuradas (impacto, dirección, urgencia, confianza).
- validation/: walk-forward con purga, CPCV, Sharpe deflactado.
- engine_ai/: la IA propone; la validación fuera de muestra decide. Nunca opera directamente.
- backtest_and_sim/ y execution/: mismo código en simulación y real (NautilusTrader, IBKR).
- product_api/ y app/: API local y app de escritorio Tauri + React.

Reglas de trabajo:
- Fases pequeñas, limpias y ejecutables; nada de programar todo de golpe.
- Explica brevemente el porqué de cada decisión técnica, sin humo ni promesas de rentabilidad.
- Señala siempre sesgos estadísticos, fallos de ejecución o riesgos operativos antes de dar algo por bueno.
- Código tipado, modular, documentado y con tests. Todo cambio va en una rama y por Pull Request.
- Al terminar cada sesión, propón la actualización de docs/ESTADO.md.
```
