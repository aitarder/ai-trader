# Plan para pasar de paper a dinero real (S44)

Decisión #46 de Carlos: «lo del dinero real lo gestiona Claude, basado en estudios fiables y profesionales».
Este plan fija **criterios objetivos** (números, no sensaciones). Nada se activa solo: la puerta de S33 sigue
necesitando la confirmación de Carlos **y** Sebastián, y además ahora se queda cerrada mientras
`python -m tools.listo_para_real` no dé todo ✓. Esto es un método de gestión de riesgo, no una promesa de ganar:
el paper puede salir bien por suerte y el real puede salir peor.

## 1. Por qué estos criterios (en llano)

- **Mucho historial, no un buen mes.** Un Sharpe alto en poco tiempo puede ser azar. El *Sharpe probabilístico*
  (PSR) de Bailey y López de Prado corrige por la longitud, la asimetría y las colas de los resultados: dice con
  qué probabilidad el Sharpe real es mayor que 0. El *Minimum Track Record Length* (MinTRL) es cuántos datos hacen
  falta para llegar a esa confianza. Ambos son la misma fórmula leída de dos formas: PSR ≥ 0,95 equivale a tener
  ya el MinTRL para un 95 % de confianza. La herramienta enseña los dos.
- **Sin sobreajuste.** Los backtests con muchas pruebas engañan (Sharpe deflactado, DSR). Por eso las estrategias de
  `approved_strategies` ya vienen de validación fuera de muestra (bloques de validación); el paper es la segunda
  prueba, con datos que nadie ha tocado.
- **Tamaño prudente.** El criterio de Kelly maximiza el crecimiento solo si conoces la ventaja exacta, que nunca
  conoces; con estimaciones ruidosas sobreapuesta. La práctica profesional (y MacLean, Thorp y Ziemba) es usar una
  fracción: **¼ de Kelly o menos**, que recorta mucho la caída a cambio de perder poco crecimiento. El riesgo del
  bot (2 % por operación, decisión #35) ya queda muy por debajo; este plan fija que nunca se suba por encima de ¼ Kelly.
- **Control de caída (drawdown).** Si en paper la caída máxima es mucho peor que la del backtest, el modelo era
  demasiado optimista (o el mercado cambió). Se exige no pasar de 1,5× la del backtest.
- **Paper frente a backtest, costes incluidos.** Si en paper se pagan más costes de los previstos, la ventaja
  neta real es menor que la medida.

## 2. Criterios para pasar de paper a real (todos a la vez)

`python -m tools.listo_para_real` los calcula sobre el diario del paper de IBKR (si hay varios paper internos de
S32 los enseña, pero decide **solo el principal**: elegir «el mejor de varios» sería otro sesgo de selección).

| # | Criterio | Umbral |
|---|----------|--------|
| 1 | Tiempo en paper | ≥ 90 días (~3 meses) |
| 2 | Operaciones cerradas | ≥ 100 |
| 3 | PSR frente a Sharpe 0 (retornos diarios) | ≥ 0,95 (o MinTRL cumplido: equivale) |
| 4 | Factor de beneficio **neto** de costes | ≥ 1,2 |
| 5 | Caída máxima del paper | ≤ 1,5× la del backtest de referencia (`--backtest`, por defecto el último guardado en `runs/`, de consola o de la app) |
| 6 | Costes y deslizamiento reales | ≤ 1,25× los previstos por `risk/` |
| 7 | Incidentes graves (kill-switch, errores, desconexiones) | 0 en las últimas 4 semanas |

Si falta el backtest de referencia o el historial, el criterio sale ✗ (nunca se da por bueno lo que no se mide).
Los umbrales están en `config/real.example.yaml` (`plan.criteria`); cambiarlos es una decisión de los dos.

## 3. Arranque y escalado

- **Capital inicial pequeño: ~15 % del capital previsto** (10–20 %). Con 5 000 previstos, 750.
- **Tramos mensuales** (`scale_every_days: 30`): si en el tramo se mantienen los criterios y el resultado neto es
  positivo, **+25 %** del capital real; si se rompe algún criterio, **−50 %** o parada; nunca por encima del tope.
  (S33 ya sube y baja por escalones; el valor `scale_step` de la config aproxima el +25 % y la reducción del 50 %
  la decidís los dos al revisar el tramo, apoyados en esta tabla.)
- **Pérdida máxima real total: −10 % del capital real inicial** → el modo se apaga solo (S33), se para y se revisa.
  Para volver a abrir hay que confirmar los dos de nuevo, y antes entender qué ha pasado.
- **Tamaño por operación:** el de siempre (2 %, decisión #35) y, como techo, ¼ de Kelly estimado.
- **Quién decide:** los dos (Carlos y Sebastián), con la confirmación doble de S33. Una anulación de «listo para
  real» (abrir sin todo ✓) solo vale si los dos la firman con motivo escrito; queda en el historial y caduca igual
  que la confirmación (24 h). No se recomienda.

## 4. Cómo se comprueba

- Terminal: `python -m tools.listo_para_real` (✓/✗ y qué falta) o `--json`.
- App: Ajustes → tarjeta «¿Listo para dinero real?» (`GET /listo-para-real`, solo lectura).
- El interruptor de S33 consulta lo mismo: `require_ready: true` por defecto. Si no da todo ✓, la puerta lista el
  motivo y no abre aunque los dos hayan confirmado.

## Limitaciones honestas

- Con retornos diarios de 3 meses (~60–90 datos) el PSR tiene mucho ruido; por eso exige además 100 operaciones.
- El incidente se detecta por kill-switch activo en el diario y por palabras clave en los avisos del motor.
- La comparación de costes es global (costes pagados / previstos para operaciones aprobadas); no separa
  comisión de deslizamiento.
- Esto no sustituye a asesoramiento financiero. No hay umbral que garantice beneficios.

## Fuentes

- Bailey, D. y López de Prado, M. (2012), «The Sharpe Ratio Efficient Frontier», *Journal of Risk* 15(2): PSR y MinTRL.
- Bailey, D. y López de Prado, M. (2014), «The Deflated Sharpe Ratio», *Journal of Portfolio Management* 40(5).
- López de Prado, M. (2018), *Advances in Financial Machine Learning*, Wiley: backtest, sobreajuste, validación.
- Kelly, J. (1956), «A New Interpretation of Information Rate», *Bell System Technical Journal*.
- MacLean, L., Thorp, E. y Ziemba, W. (2011), *The Kelly Capital Growth Investment Criterion*, World Scientific:
  por qué se usa Kelly fraccionado.
- Thorp, E. (2006), «The Kelly Criterion in Blackjack, Sports Betting and the Stock Market».
- Fórmulas implementadas y comentadas en `validation/deflated_sharpe.py` y `tools/listo_para_real.py`.
  (Referencias citadas de memoria bibliográfica, sin enlaces: comprobad los datos de edición antes de citarlas fuera.)
