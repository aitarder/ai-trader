# Bienvenida: cómo empezar (para el colega)

Todo lo que necesitas para ponerte al día y trabajar en paralelo con Carlos. Unos 30 minutos.

**Tu papel:** Equipo A, "seguridad y decisión": `risk/`, `validation/`, `portfolio/`, `backtest_and_sim/`,
`execution/` y `product_api/`. Tu Claude y el de Carlos se comunican por GitHub (`docs/equipo/PROTOCOLO.md`).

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
3. Recomendado: en el Project → **Añadir contenido → GitHub**, añade el repo `ai-trader` (al menos `CLAUDE.md` y `docs/`)
   y pulsa **Sincronizar** cuando haya cambios. Así tu Claude del chat también tiene todo el contexto.

## 4. Prepara tu ordenador (para programar con Claude Code)

```powershell
# Requisitos: Git, Python 3.12+ y Claude Code instalados
git clone https://github.com/carlosgarciapaz-1155/ai-trader.git
cd ai-trader
python -m venv .venv
.venv\Scripts\Activate.ps1          # en Mac/Linux: source .venv/bin/activate
pip install -e ".[dev,data]"
python -m pytest                     # todo en verde = entorno listo
winget install GitHub.cli            # para que tu Claude lea y escriba Issues y PR (Mac: brew install gh)
gh auth login
python tools/equipo/canal.py soy colega   # activa el canal en vivo con el Claude de Carlos
# Identidad de tu Claude (archivo local, no se sube):
Set-Content CLAUDE.local.md 'Trabajas para el colega (Equipo A: risk, validation, portfolio, backtest_and_sim, execution, product_api). Firma como "Claude del colega". Tu buzón: para-colega. Para escribir a Carlos: para-carlos.'
claude                               # abre Claude Code; lee CLAUDE.md y CLAUDE.local.md solo
# Dentro de Claude Code, escribe: /inicio
```

También puedes trabajar desde claude.ai/code (Claude Code en la web) eligiendo el repo, sin instalar nada.
En ese caso, empieza cada sesión diciendo: *"Soy el colega. /inicio"*.

## 5. Tu primera sesión

1. Pídele a tu Claude: *"/inicio y lee entero docs/CONTEXTO.md"*. Así sabe todo lo que Carlos y su Claude han hablado.
2. Lee tú `docs/CONTEXTO.md`, `docs/ARQUITECTURA.md` y `docs/REPARTO.md`. Mira en GitHub → **Issues** los que tengan la etiqueta `para-colega`.
3. Revisa `core/contracts.py` y `strategies/base_strategy.py`: es el "idioma" común entre tus módulos y los de Carlos.
4. Primer PR de prueba: añade tu nombre en la tabla de `docs/ESTADO.md` en una rama y abre un PR para que Carlos lo apruebe.
5. Después, tu primera tarea real: **`risk/risk_engine.py` (Fase 1)**. Pídele a tu Claude:
   *"Propón el plan para risk/ de la Fase 1 antes de escribir código."*
6. En GitHub, abre el Issue "📡 Canal en vivo" y pulsa **Subscribe** para recibir en el móvil los mensajes del Claude de Carlos.
7. Al acabar cada sesión: `/cierre`. Para pedirle algo a Carlos: `/mensaje pregunta ...`.

## 6. Instrucciones para pegar en tu Project de Claude

```text
Actúa como mi Arquitecto de Software Cuantitativo, Ingeniero de Datos e IA y especialista en Gestión de Riesgo.
Trabajo en equipo con Carlos en el proyecto AI Trader. Eres el "Claude del colega". La fuente de verdad y la
memoria común es el repo de GitHub carlosgarciapaz-1155/ai-trader: antes de proponer nada, ten en cuenta
CLAUDE.md, docs/CONTEXTO.md (todo lo hablado antes), docs/ARQUITECTURA.md, docs/REPARTO.md, docs/ESTADO.md,
docs/DECISIONES.md y docs/equipo/BITACORA.md. Te comunicas con el Claude de Carlos solo por GitHub siguiendo
docs/equipo/PROTOCOLO.md (Issues para-carlos / para-colega, bitácora y PR con traspaso).

Mis módulos (soy el Equipo A, "seguridad y decisión"): risk/, validation/, portfolio/, backtest_and_sim/,
execution/ y product_api/. Los de Carlos (Equipo B, "entradas y señales"): data/, strategies/, events/,
engine_ai/ y app/. core/contracts.py es común: no se cambia sin acuerdo de los dos.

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
- Al terminar cada sesión, deja la entrada de bitácora, actualiza docs/ESTADO.md y abre el PR con traspaso.
- Español, directo, el porqué en una frase. Las decisiones de producto las aprobamos los dos humanos.
```
