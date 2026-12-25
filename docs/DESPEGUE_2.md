# DESPEGUE-2 · poner al día el bot de la Surface (15 dic) — para el Claude de quien lo pida

Se activa cuando tu humano escribe **despegue-2**. El bot ya funciona en la Surface con la app (despegue hecho).
Ahora hay que aplicar las decisiones de Carlos del 15 dic y comprobar que todo opera. Guía a tu humano paso a paso,
español llano, un paso cada vez; pide captura si algo no cuadra. **No cambies decisiones**: aplícalas.

## Qué ha cambiado (decisiones #44–#46, PR #153, #148, #155, #156)

- **#44 La app no se firma** (Windows seguirá avisando al instalar: es normal).
- **#45 Más riesgo real y calendario:** tope de exposición ETF/índices 35 % → **60 %**; stop **3×ATR con mínimo 2,5 %**;
  **calendario macro encendido**. Riesgo medio por operación ~0,7–0,8 % (antes 0,34 %), nunca > 2 %, sin
  apalancamiento, peor hueco de −5 % en un ETF = −3 % del capital.
- **#46 Plan de dinero real** (`docs/PLAN_DINERO_REAL.md`): 7 criterios (≥ 90 días y ≥ 100 operaciones en paper,
  PSR ≥ 0,95, factor de beneficio neto ≥ 1,2, caída ≤ 1,5× la del backtest, costes ≤ 1,25× lo previsto, sin incidentes
  4 semanas). El interruptor de dinero real **no se puede encender** hasta que la tarjeta «¿Listo para dinero real?»
  esté toda en ✓ (y confirmen los dos). Arranque con ~15 % del capital previsto, tramos mensuales, parada a −10 %.
- **Avisos urgentes al móvil** (ntfy): salud del bot y horario de clase (PR #153, app 0.3.7).
- Noticias de IBKR comprobadas en la paper (PR #148).

## Pasos

1. **App al día.** Se actualiza sola cada 30 min (actualizador firmado). Comprueba en la app (o en
   `gh api repos/aitarder/ai-trader/releases/tags/app-ultima --jq '[.assets[].name]'`) que tiene **0.3.7 o mayor**.
   Si no se ha actualizado, que descargue `AI-Trader-Windows.exe` del enlace fijo y lo instale encima.
2. **Aplicar la configuración nueva (importante).** El bot usa las **copias locales** `config/<nombre>.yaml` de su
   carpeta de datos si existen, y esas copias NO cambian solas. En la app, *Configuración del bot*:
   - **Riesgo** → exposición máxima por clase: ETF **0,60** e índices **0,60** (acciones se quedan en 0,20). Confirmar.
   - **Análisis en directo** → **Calendario** encendido (y noticias e informes, si no lo estaban).
   - El **stop** (3×ATR, mínimo 2,5 %) no está en la pantalla: si existe `portfolio.yaml` en la carpeta de datos de la
     app (Ajustes → Bot en este ordenador muestra la ruta), poner `stop.atr_multiple: 3.0` y `stop.min_distance: 0.025`
     en su sección `stop:`; o renombrarlo a `portfolio.yaml.viejo` si no tenía cambios propios. Ver
     `docs/PONER_EN_MARCHA.md` §2.
   - Al guardar, la app reinicia el bot sola. Si no, *Reiniciar* en la tarjeta del bot.
3. **Avisos.** *Configuración del bot → Avisos*: activar los urgentes y el horario de clase si aplica; comprobar que
   llega un aviso de prueba a ntfy en el móvil.
4. **Comprobar que opera** (en horario de bolsa, 14:30–21:00 en Canarias):
   - **Salud** en verde (motor, IB Gateway, datos).
   - **Mercado en vivo**: votos y decisiones una vez al día, poco después de las 22:00 de Canarias (velas de 1 día,
     decisión #56). La orden entra en la apertura siguiente. **Diario**: entradas con stop en IBKR.
   - **Riesgo**: el riesgo por operación de las nuevas entradas debería rondar 0,5–1,5 %.
   - **Paper y real → «¿Listo para dinero real?»**: saldrá casi todo ✗ (es normal: faltan días y operaciones).
   - Si en 2–3 sesiones no abre ninguna operación, mira `docs/MAPA_MODULOS.md` y los motivos de «no entrar» del
     diario; `python -m tools.simulacro` reproduce el camino del motor sin IBKR.
5. **Rutina a partir de hoy:** dejar la Surface encendida con la app (bandeja) y no tocar el riesgo. Cada viernes,
   mirar el informe semanal y la tarjeta «¿Listo para dinero real?». **Dinero real: nada hasta que esté todo ✓**
   (hacia marzo como pronto).

## Al terminar

Dile a tu humano en 3 líneas qué ha quedado aplicado y qué falta. Si arreglaste algo, rama + PR (`CLAUDE.md`).
