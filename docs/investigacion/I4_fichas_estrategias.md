# I4 — Fichas de las estrategias 4 a 12

> Bloque de investigación I4 (Carlos). Una ficha por estrategia del catálogo de `docs/ARQUITECTURA.md`, todas con
> la misma estructura. Termina con **"Propuesta concreta"** (orden de implementación) y **"Bloques propuestos"**.
> Fecha: 5 de diciembre de 2026. Todo lo que no se ha podido comprobar en una fuente está marcado como
> **estimación** o **hipótesis a medir**.

## Cómo leer este documento (para principiantes)

- **Voto:** cada estrategia no compra ni vende: devuelve un `Signal` (LONG, SHORT o FLAT, con `strength` y
  `confidence` entre 0 y 1). El director (`portfolio/`) junta los votos; el riesgo (`risk/`) decide el tamaño.
- **Velas diarias:** hoy `data/` solo tiene velas diarias (Yahoo, CCXT, CSV). Todas las reglas de abajo usan la
  vela **cerrada**; la orden se ejecuta en la apertura de la vela siguiente (principio 3).
- **"Caída tras publicarse":** McLean y Pontiff estudiaron 97 anomalías publicadas: su rentabilidad fue de media un
  **26 % menor fuera de la muestra** del estudio y un **58 % menor después de publicarse**
  ([McLean y Pontiff, 2016](https://econpapers.repec.org/RePEc:bla:jfinan:v:71:y:2016:i:1:p:5-32)). Regla práctica
  para todas las fichas: **esperar como mucho la mitad** de lo que dice el estudio original.
- **Costes de referencia (de I1):** ida y vuelta **sin comisión** ≈ **0,22 %** en ETF y **0,32 %** en acciones de
  EE. UU. líquidas; con la comisión mínima de 1 USD, **0,42–0,52 %** en órdenes de 1.000–2.000 USD de acciones
  (0,32–0,42 % en ETF). Cripto ≈ 0,4 % + comisión.
- **Las 3 ★ ya hechas:** `trend_v1` (cruce de medias 20/50 + Donchian 20), `mean_reversion_v1` (RSI 14 + Bollinger
  20, FLAT con tendencia fuerte) y `momentum_v1` (ranking 6-1 meses dentro de un universo; recibe `BarReader`).

## Hallazgos que afectan a varias fichas (leer antes que las fichas)

Al encajar las 9 estrategias en el código actual han salido cuatro problemas que **no son de ninguna estrategia en
concreto** sino del flujo. No los decido yo: son decisiones de Carlos y Sebastián (ver "Propuesta concreta").

1. **No existe salida por tiempo.** Hoy una posición solo se cierra si salta el stop (lo hace cumplir el motor) o si
   la votación se pone **en contra** más allá de `exit_threshold` (regla 9 de S2, `portfolio/director.py`). Un voto
   FLAT **no cierra nada**. Varias estrategias de aquí tienen salida por tiempo (resultados: ~20 velas; cambio de
   mes: 4 velas; pánico: ~10 velas). Sin una salida por tiempo, la posición se queda abierta hasta el stop.
   Truco posible sin tocar nada: que la estrategia vote en contra al acabar la ventana; es poco honesto (no predice
   una bajada) y además ensucia el ML. **Mejor:** una salida por tiempo en el director (bloque propuesto para
   Sebastián).
2. **Las estrategias "especialistas" quedan diluidas.** En S2 un FLAT "vota 0 pero cuenta en el denominador". Con N
   grupos independientes y un único voto LONG de `strength` 1 y `confidence` 0,5, la puntuación es 0,5/N y la
   probabilidad de votación 0,5 + 0,25/N. Para llegar a `min_probability` = 0,55 hace falta **N ≤ 5**. Con 9–12
   estrategias, una que solo opina en momentos raros (pánico, resultados, cambio de mes) **no podrá abrir nunca una
   operación sola**, aunque tenga razón. Propuesta a decidir: distinguir **abstención** ("esto no es lo mío": activo
   fuera de su ámbito o fuera de su ventana) de **FLAT de verdad** ("creo que hay que estar fuera"). Se puede hacer
   sin cambiar tipos: por ejemplo "FLAT con `confidence` = 0 no cuenta en el denominador" (hoy `BaseStrategy._flat`
   ya pone `confidence` 0). Es un cambio en la regla (1) de S2 y en el docstring de `Signal`, así que lo deciden
   los dos.
3. **Cortos.** Con `allow_short: false` un voto SHORT solo sirve para **cerrar** largos. La estrategia 6 (pares) no
   tiene sentido sin cortos y sin órdenes "en paquete" (ver su ficha).
4. **Pocas operaciones = validación débil.** Pánico (9), resultados (8) y parte de estacionalidad (11) generan pocas
   operaciones por activo. El Sharpe deflactado y CPCV de `validation/` necesitarán muchos años o muchos activos para
   dar un veredicto. Cada variante probada debe quedar en `trial_registry` (C6).

## Tabla resumen

| # | Estrategia (id propuesto) | Evidencia | Diversifica frente a las ★ | Datos | Encaje en la interfaz |
| --- | --- | --- | --- | --- | --- |
| 4 | Ruptura de rango con volumen (`breakout_v1`) | Media, decae tras 1990 | Baja (se parece a `trend_v1`) | Ya los tenemos | Directo (`BaseStrategy`) |
| 5 | Compresión de volatilidad (`squeeze_v1`) | Débil (sin estudios serios) | Baja (otra ruptura) | Ya los tenemos | Directo |
| 6 | Pares / spread (`pairs_v1`) | Buena hasta 2002, luego decae | Alta | Ya los tenemos (precios) | **Difícil**: cortos y dos patas |
| 7 | Momentum de series temporales (`tsmom_v1`) | Buena (un siglo), con críticas | Media (alta en bolsa, baja en bonos/materias) | Ya los tenemos | Directo |
| 8 | Reacción a resultados (`earnings_v1`) | Fuerte antes; casi muerta en grandes | Alta | **Faltan** (calendario y sorpresa) | Necesita fuente nueva + salida por tiempo |
| 9 | Pánico y rebote VIX (`panic_rebound_v1`) | Media | Alta frente a tendencia; parecida a reversión | VIX por Yahoo (C5 en rama) | `BarReader` + salida por tiempo |
| 10 | Volatilidad objetivo (`vol_target_v1`) | Buena en bolsa, discutida fuera de muestra | — (es tamaño, no dirección) | Ya los tenemos | **No es un voto**: va al tamaño |
| 11 | Estacionalidad (`seasonality_v1`) | Buena y larga (80 años, 31 de 35 países) | Muy alta | Ya los tenemos + calendario de festivos | Directo + salida por tiempo |
| 12 | Filtro de régimen (`regime_v1`) | Media (práctica + modelos de régimen) | — (pondera a las demás) | Ya los tenemos (SPY, VIX) | **No vota**: `EventSource` hacia el director |

---

## Ficha 4 — Ruptura de rango con volumen (`breakout_v1`)

**Qué es:** cuando el precio lleva un tiempo encerrado en un rango estrecho y lo rompe con un volumen inusual, se
apuesta a que sigue en la dirección de la ruptura.

**Lógica exacta (valores de partida; rangos para probar entre paréntesis):**

- Rango = máximo de `high` y mínimo de `low` de las `range_window` = 20 velas **anteriores** a la actual (15–40).
- Consolidación: `(máximo − mínimo) ≤ max_range_atr × ATR(14)`, con `max_range_atr` = 5 (4–7). Sin consolidación →
  FLAT (es lo que la distingue de `trend_v1`, que también mira el canal Donchian 20).
- Volumen relativo = volumen de la vela / media del volumen de las 20 anteriores. Hace falta ≥ `min_rel_volume` =
  1,5 (1,3–2,0).
- **Entrada LONG:** cierre > máximo del rango + consolidación + volumen. **SHORT:** cierre < mínimo, simétrico
  (con `allow_short: false` solo sirve para salir de largos).
- **Mantener:** la estrategia sigue votando LONG mientras el cierre siga por encima del nivel roto y no hayan pasado
  `hold_bars` = 10 velas desde la ruptura (5–20). Para saber cuándo fue la ruptura, la estrategia la busca en las
  últimas `hold_bars` velas (sin estado interno: mismo `now` → mismo voto).
- **Ruptura fallida:** si el cierre vuelve por debajo de la mitad del rango → vota SHORT con `strength` 0,5 (sirve
  para cerrar; la literatura no da una cifra fiable de cuánto revierten las rupturas fallidas: es una hipótesis).
- `strength` = 0,5 + 0,5 × clip((volumen relativo − 1,5) / (3 − 1,5), 0, 1). `confidence` = 0,5 fija (la calibra
  `portfolio/`).
- `min_history` = `range_window` + 15 (para el ATR).

**Datos:** OHLCV diario. **Ya los tenemos** en `data/`. Ojo: el volumen de cripto de CCXT es el de **un** exchange
(parcial); el de índices de Yahoo es el agregado del índice; forex no tiene volumen fiable → FLAT en forex.

**Horizonte:** `Horizon.SHORT` (días a dos semanas). Monte Carlo del director usa 5 velas para SHORT.

**Régimen:** gana al salir de una consolidación hacia una tendencia nueva. Pierde en mercados laterales con
"falsas rupturas" y en días de noticias (el gap salta el stop).

**Evidencia:**

- Brock, Lakonishok y LeBaron probaron la regla "trading range break" en el Dow Jones de 1897 a 1986 con bootstrap y
  encontraron que las señales de compra daban más rentabilidad que las de venta
  ([BLL, 1992](https://econpapers.repec.org/RePEc:bla:jfinan:v:47:y:1992:i:5:p:1731-64)).
- Sullivan, Timmermann y White ampliaron el universo de reglas con el "Reality Check" para corregir la búsqueda
  masiva de reglas (data snooping); la ventaja de la mejor regla **no se repitió** en los diez años posteriores a
  la muestra original ([STW, 1999](https://econpapers.repec.org/RePEc:bla:jfinan:v:54:y:1999:i:5:p:1647-1691);
  [versión abierta](https://www.fmg.ac.uk/sites/default/files/2020-11/dp303.pdf)).
- La revisión de Park e Irwin (95 estudios modernos: 56 positivos, 20 negativos, 19 mixtos) concluye que el análisis
  técnico daba beneficio en varios mercados **al menos hasta principios de los 90**, y avisa de problemas de
  método (data snooping, costes) en la mayoría de estudios
  ([Park e Irwin, 2007](https://econpapers.repec.org/RePEc:bla:jecsur:v:21:y:2007:i:4:p:786-826)).
- Filtro de volumen: las acciones con volumen inusualmente alto durante un día o una semana tienden a subir el mes
  siguiente (prima de alto volumen) ([Gervais, Kaniel y Mingelgrin, 2001](https://sites.duke.edu/sgervais/?p=64)).
  Es evidencia sobre el volumen, **no** sobre rupturas con volumen: no he encontrado un estudio académico de la
  combinación exacta.
- **Caída tras publicarse:** fuerte (BLL → STW y Park e Irwin). Esperar poco.

**Riesgos y sesgos:** look-ahead si el rango incluye la vela actual (hay que usar las N **anteriores**); muchas
variantes posibles (ventana, k, volumen) → registrar todas en `trial_registry`; supervivencia en acciones sueltas
(ver I2); gaps de apertura que hacen que la entrada real quede lejos del nivel roto.

**Frecuencia y costes (estimación):** con los dos filtros, unas 3–8 señales por activo y año. Con 0,22 % (ETF) –
0,5 % (acciones pequeñas) por ida y vuelta, la ganancia media por operación tiene que superar con margen ~0,5 %.
Usar preferentemente ETF y acciones grandes.

**Correlación esperada con las ★ (hipótesis a medir):** alta con `trend_v1` (ρ ≈ 0,5–0,7: ambas compran al
romper el canal de 20 velas); media con `momentum_v1`; negativa con `mean_reversion_v1` (que vende la subida
extrema). → Meterla en el **grupo de tendencia** de `correlation_groups`.

**Encaje en la interfaz:** directo. `BreakoutStrategy(params=None)` hereda de `BaseStrategy`, solo usa `bars` del
propio activo. Necesita la salida por tiempo (hallazgo 1) para no depender solo del stop.

---

## Ficha 5 — Ruptura de volatilidad por compresión (`squeeze_v1`)

**Qué es:** tras un periodo de volatilidad anormalmente baja suele venir una expansión; se entra en la dirección en
la que el precio sale de la compresión.

**Lógica exacta (valores de partida):**

- Ancho de Bollinger = 4 × σ(20) / media(20) de los cierres.
- Compresión: el ancho actual está en el `squeeze_pct` = 10 % más bajo de sus últimas `lookback` = 250 velas
  (5–20 %; 120–500 velas).
- Disparo: dentro de las `arm_bars` = 5 velas siguientes a una compresión, cierre por encima de la banda superior →
  LONG; por debajo de la inferior → SHORT.
- Mantener mientras el cierre siga fuera de la media de 20 a favor y hasta `hold_bars` = 10 velas; si cierra al
  otro lado de la media → FLAT.
- `strength` = clip((ancho actual / ancho en la compresión − 1) / 1, 0, 1) (cuánto se ha expandido ya: hasta el
  doble = 1). `confidence` = 0,5.

**Datos:** OHLCV diario. **Ya los tenemos.**

**Horizonte:** `Horizon.SHORT`.

**Régimen:** gana antes de expansiones de volatilidad con dirección (salida de un rango tras noticias). Pierde
cuando la expansión no tiene dirección (sube y baja) y en compresiones que duran mucho.

**Evidencia:**

- Que la volatilidad se agrupa (a calma le sigue calma, a turbulencia, turbulencia) y que la reciente predice la
  próxima está bien documentado; por eso funciona la volatilidad objetivo (ficha 10)
  ([Harvey y otros, 2018](https://www.man.com/insights/the-impact-of-volatility-targeting)). Eso predice **cuánto**
  se moverá, no **hacia dónde**.
- **No he encontrado ningún estudio académico revisado** que muestre beneficio de la "compresión de Bollinger" o de
  patrones NR4/NR7 después de costes. Un estudio no académico publicado en un blog de TradingView dice haber
  probado unos 7,2 millones de combinaciones de la compresión de Bollinger sin ninguna significativa tras
  corregir por pruebas múltiples
  ([TradingView, sin revisión](https://www.tradingview.com/chart/ES1!/FwfqO55g-Buy-the-Panic-What-20-Million-Bollinger-Tests-Found/));
  no es una fuente fiable, pero no apoya la estrategia.
- **Caída tras publicarse:** no aplicable (no hay estudio de partida). La evidencia es la más débil de las nueve.

**Riesgos y sesgos:** el percentil del ancho debe calcularse solo con velas pasadas; muy sensible a parámetros
(fácil encontrar una combinación "buena" por azar); se solapa con la ficha 4.

**Frecuencia y costes (estimación):** 2–6 señales por activo y año; mismo peso de costes que la ficha 4.

**Correlación esperada:** alta con `breakout_v1` (ρ ≈ 0,6–0,8, hipótesis) y con `trend_v1`. → Grupo de tendencia.

**Encaje:** directo (`SqueezeStrategy(params=None)`). **Recomendación:** no hacerla como estrategia aparte al
principio; si la ficha 4 pasa validación, probar la compresión como **segundo disparador** dentro de
`breakout_v1` (contando la variante en `trial_registry`).

---

## Ficha 6 — Pares / spread estadístico (`pairs_v1`)

**Qué es:** dos activos que históricamente se mueven juntos (KO/PEP, dos ETF de un mismo sector…). Cuando se
separan mucho, se compra el barato y se vende el caro, esperando que vuelvan a juntarse. No depende de si el
mercado sube o baja.

**Lógica exacta (valores de partida):**

- Pares candidatos: **lista fija en config** (mismo sector o mismo índice en dos ETF), no búsqueda automática sobre
  miles de pares (eso multiplica el data snooping).
- Formación (cada `refit_bars` = 63 velas, solo con datos hasta `now`): β por mínimos cuadrados de
  ln(A) sobre ln(B) en las últimas `formation` = 252 velas; el par solo es válido si el spread pasa una prueba de
  estacionariedad (Engle-Granger, p < 0,05) **o**, más simple y como en Gatev y otros, si la suma de distancias al
  cuadrado de los precios normalizados está entre las más bajas de la lista.
- Spread s = ln(A) − β·ln(B); z = (s − media(s, 60)) / σ(s, 60).
- **Entrada:** z ≥ +2 → A caro: voto SHORT en A y LONG en B. z ≤ −2 → al revés.
- **Salida:** |z| ≤ 0,5 → FLAT en las dos patas. **Stop de ruptura del par:** |z| ≥ 4 o 20 velas sin converger →
  cerrar (la relación puede haberse roto).
- `strength` = clip((|z| − 2) / 2, 0, 1) × 0,5 + 0,5. `confidence` = 0,5, menos si el p-valor está cerca de 0,05.

**Datos:** cierres diarios de ambas patas. **Ya los tenemos.** Para acciones sueltas, el sesgo de supervivencia
importa mucho (pares que quebraron no aparecen) → depende de I2.

**Horizonte:** `Horizon.SHORT`–`MEDIUM` (días a pocas semanas).

**Régimen:** gana con correlaciones estables y en turbulencias largas; Do y Faff encontraron que funcionaba bien
en periodos prolongados de turbulencia, incluida la crisis de 2008
([Do y Faff, 2010](https://rpc.cfainstitute.org/en/research/financial-analysts-journal/2010/does-simple-pairs-trading-still-work)).
Pierde cuando uno de los dos cambia de verdad (fusión, quiebra, cambio de negocio): el spread no vuelve.

**Evidencia:**

- Gatev, Goetzmann y Rouwenhorst (1962–2002): emparejando acciones por distancia mínima de precios normalizados,
  una regla simple dio hasta ~11 % anual de exceso de rentabilidad en carteras autofinanciadas, por encima de costes
  conservadores; el efecto es distinto de la simple reversión a corto plazo
  ([GGR, 2006](https://econpapers.repec.org/RePEc:oup:rfinst:v:19:y:2006:i:3:p:797-827);
  [NBER](https://nber.org/papers/w7032)).
- Do y Faff confirmaron que la rentabilidad **va bajando** con el tiempo; la cifra que dan para 2003–2009 es de
  solo 0,24 % (el resumen que he podido leer no aclara la unidad; por el contexto, al mes) ([Do y Faff, 2010](https://ideas.repec.org/a/taf/ufajxx/v66y2010i4p83-95.html)).
- Con comisiones, impacto y coste de préstamo para el corto, sigue habiendo beneficio pero mucho menor: unos 30 pb
  al mes en pares bien emparejados del mismo subsector, y ~24 pb al mes en el 30 % de acciones más grandes
  ([Do y Faff, 2012](https://strathprints.strath.ac.uk/id/eprint/41722)).
- **Caída tras publicarse:** documentada (de ~1 % al mes en los primeros estudios a mucho menos después).

**Riesgos y sesgos:** β y prueba de cointegración estimados con datos futuros (look-ahead clásico); elegir pares
mirando todo el histórico (sesgo de selección); supervivencia; coste de préstamo del corto (no lo modela
`risk/costs.py`); **riesgo de pata**: que se ejecute una pata y la otra no.

**Frecuencia y costes:** dos patas → **el doble** de costes por operación (≈ 0,44 % en ETF, ≈ 0,64–1 % en
acciones), más el préstamo. Con 10–20 aperturas al año por par, los costes se comen buena parte del 0,24–0,3 %
mensual de los estudios.

**Correlación esperada:** baja con las tres ★ (neutral al mercado); algo positiva con `mean_reversion_v1` (ambas
apuestan por la vuelta). Es, sobre el papel, la que **más diversifica**.

**Encaje en la interfaz (el problema):** el contrato vota **activo por activo** y `risk/` aprueba **orden por
orden**. Para pares hacen falta: (a) cortos permitidos; (b) que las dos patas se aprueben o se bloqueen **juntas**
y con tamaños ligados por β; (c) salida conjunta. Nada de eso existe y requiere cambiar `core/` (dueño Sebastián)
y decidir cortos (pendiente de los dos). Con `allow_short: false` la estrategia se queda en "comprar la pata
barata", que ya no es neutral al mercado y se parece a `mean_reversion_v1`. **Recomendación:** dejarla para el
final, cuando se decidan cortos y "órdenes en paquete".

---

## Ficha 7 — Momentum de series temporales (`tsmom_v1`)

**Qué es:** mirar solo el propio activo: si ha subido en el último año (por encima del tipo sin riesgo), estar
comprado; si ha bajado, fuera (o corto). A diferencia de `momentum_v1`, no compara con otros activos.

**Lógica exacta (valores de partida):**

- Se calcula **solo con el último cierre de mes ya cerrado** (así la señal cambia como mucho una vez al mes y es
  estable entre llamadas; sin estado interno).
- Rentabilidades a `lookbacks` = 21, 63 y 252 velas (1, 3 y 12 meses), como la combinación de Hurst, Ooi y
  Pedersen. Si hay tipo sin riesgo disponible, se le resta (opcional, ver Datos).
- Puntuación = media de los signos de las tres: va de −1 a +1.
- **LONG** si puntuación > 0; **SHORT** si < 0 (con `allow_short: false` = salir); FLAT si 0.
- `strength` = |puntuación| (1/3, 2/3 o 1). `confidence` = 0,5, bajando a 0,25 si la volatilidad de 20 velas está
  por encima del doble de la de 252 (los giros bruscos tras pánicos son donde el momentum se estrella:
  [Daniel y Moskowitz, 2016](https://www.nber.org/papers/w20439)).
- `min_history` = 276 (252 velas antes del último cierre de mes, más hasta 23 sesiones del mes en curso).

**Datos:** cierres diarios. **Ya los tenemos.** Universo recomendado: ETF de índices de bolsa de varias regiones,
ETF de bonos (p. ej. de Tesoro), oro y materias primas, y BTC/ETH. Tipo sin riesgo: `^IRX` (letra a 13 semanas)
en Yahoo — **sin comprobar** que nuestra fuente lo descargue bien; la versión sin restar el tipo vale para empezar.

**Horizonte:** `Horizon.LONG` (semanas a meses). Monte Carlo usa 60 velas.

**Régimen:** gana en tendencias macro largas y en años extremos (MOP: rinde mejor "en mercados extremos"; Hurst y
otros: muy bien en crisis largas como 2008). Pierde en giros bruscos (marzo de 2009, abril de 2020) y en mercados
sin tendencia con mucho ruido.

**Evidencia:**

- En 58 futuros líquidos (índices de bolsa, divisas, materias primas y bonos), la rentabilidad de los últimos 12
  meses predice la del mes siguiente; el efecto dura alrededor de un año y luego se revierte en parte
  ([Moskowitz, Ooi y Pedersen, 2012](https://econpapers.repec.org/RePEc:eee:jfinec:v:104:y:2012:i:2:p:228-250);
  [SSRN](https://papers.ssrn.com/abstract=2089463)).
- Con datos desde 1880, una cartera de seguimiento de tendencia fue rentable de forma consistente durante más de
  un siglo ([Hurst, Ooi y Pedersen, 2017](https://www.aqr.com/insights/research/journal-article/a-century-of-evidence-on-trend-following-investing)).
  Ojo: los autores trabajan en un gestor (AQR) que vende esta estrategia.
- **Crítica importante:** activo por activo hay poca evidencia de predictibilidad, dentro y fuera de muestra; la
  estrategia gana dinero, pero casi lo mismo que una regla basada en la media histórica que no necesita
  predictibilidad ([Huang y otros, 2020](https://econpapers.repec.org/RePEc:eee:jfinec:v:135:y:2020:i:3:p:774-794)).
- Cripto: hay un efecto fuerte de momentum de series temporales
  ([Liu y Tsyvinski, 2021](https://econpapers.repec.org/RePEc:oup:rfinst:v:34:y:2021:i:6:p:2689-2727.)), con pocos
  años de historia.
- **Caída tras publicarse:** Hurst y otros comentan el aumento de dinero en la estrategia y de correlaciones entre
  mercados desde la crisis de crédito; no he encontrado una cifra fiable de cuánto cayó.

**Riesgos y sesgos:** pocas decisiones independientes (≈ 12 al año por activo) → se necesitan muchos activos o
años; correlación alta entre activos de bolsa (un universo solo de bolsa estadounidense es casi una sola apuesta);
look-ahead si se usa el cierre del mes actual sin haber terminado; en ETF apalancados o con contango (materias
primas), el ETF no replica el futuro.

**Frecuencia y costes:** pocos cambios (estimación: 2–5 por activo y año). Con 0,22 % en ETF el coste anual es
≈ 0,5–1 %: **la de menor peso de costes** de todas.

**Correlación esperada:** alta con `trend_v1` en el mismo activo de bolsa (ρ ≈ 0,5–0,7, hipótesis: las dos son
tendencia, una a 20/50 velas y otra a 1–12 meses); media con `momentum_v1` (MOP muestran que están relacionadas);
negativa con `mean_reversion_v1`. Diversifica de verdad solo si se aplica a **bonos, oro y materias primas**, donde
hoy no opera ninguna ★ con su propio horizonte. → Grupo de tendencia.

**Encaje:** directo y el más sencillo de los nueve: `TimeSeriesMomentumStrategy(params=None)`, solo usa `bars`.

---

## Ficha 8 — Reacción a resultados empresariales (`earnings_v1`)

**Qué es:** tras una sorpresa en los beneficios, el precio solía seguir moviéndose en la dirección de la sorpresa
durante semanas (PEAD, deriva posterior al anuncio).

**Lógica exacta (valores de partida):**

- Evento: publicación de resultados trimestrales con BPA real y estimado. Momento conocido: si se publica
  "post-market", el dato es utilizable en la vela del **día siguiente**; si "pre-market", en la del mismo día. La
  primera vela que puede usarlo es la del día 1 (reacción); la orden entra en la apertura del día 2.
- Sorpresa % = (BPA real − BPA estimado) / |BPA estimado|; reacción = rentabilidad del activo menos la de SPY entre
  el cierre previo al anuncio y el cierre del día 1 (EAR).
- **LONG** si sorpresa ≥ +5 % **y** reacción ≥ +2 % **y** volumen del día 1 ≥ 2 × media de 20 velas. **SHORT**
  simétrico.
- **Mantener** `hold_bars` = 20 velas (10–60), luego salir (necesita la salida por tiempo, hallazgo 1). Fuera de
  esa ventana → abstención (hallazgo 2).
- `strength` = 0,5 + 0,5 × clip((|reacción| − 2 %) / 6 %, 0, 1). `confidence` = 0,5.
- Solo acciones; ETF, índices y cripto → abstención.

**Datos:** **no los tenemos.** Ni `data/` ni `events/` tienen calendario ni sorpresas de resultados. Candidata a
fuente: Alpha Vantage `EARNINGS` (lo he comprobado con IBM): devuelve por trimestre `reportedDate`, `reportedEPS`,
`estimatedEPS`, `surprise`, `surprisePercentage` y `reportTime` (pre/post-market) desde 1996. Dudas antes de
fiarse: (a) no sabemos si el estimado es el consenso **de aquel día** o una versión revisada después; (b) en IBM
todo lo anterior a 2000 sale como "pre-market", lo que parece un relleno; (c) solo cubre empresas vivas
(supervivencia, ver I2). Encaja como un `EventSource` nuevo en `events/` (dueño Carlos), parecido a `fear.py`.

**Horizonte:** `Horizon.SHORT` (unas semanas).

**Régimen:** gana en temporada de resultados en acciones pequeñas y poco seguidas. Pierde en acciones grandes
(ya no hay deriva) y cuando el mercado entero se mueve fuerte en la misma ventana.

**Evidencia:**

- La deriva se concentra en acciones muy ilíquidas: una cartera larga-corta por sorpresa ganaba 0,04 % al mes en
  las más líquidas y 2,43 % en las más ilíquidas, y los costes de transacción se comían el **70–100 %** del
  beneficio sobre el papel ([Chordia y otros, 2009](https://econpapers.repec.org/RePEc:taf:ufajxx:v:65:y:2009:i:4:p:18-32)).
- En acciones grandes la deriva **no existe desde 2006** y en microcaps ha desaparecido recientemente: hoy el
  precio incorpora la sorpresa el mismo día del anuncio
  ([Martineau, 2022](https://econpapers.repec.org/RePEc:now:jnlcfr:104.00000122)).
- Debate abierto: dos trabajos de 2025 dicen que sigue viva, pero Subrahmanyam muestra que, quitando las microcaps,
  el efecto deja de ser significativo (estadístico t de 1,43)
  ([UCLA Anderson Review, 2025](https://anderson-review.ucla.edu/is-post-earnings-announcement-drift-a-thing-again)).
- **Caída tras publicarse:** de las más claras de toda la literatura.

**Riesgos y sesgos:** usar el resultado antes de su hora real de publicación (look-ahead muy fácil); estimados
revisados a posteriori; supervivencia; gaps enormes el día del anuncio (el stop no protege); comisión mínima de
1 USD en órdenes pequeñas.

**Frecuencia y costes:** 4 eventos por acción y año, de los que pasarán el filtro pocos. Con 0,32–0,5 % de ida y
vuelta en acciones, y una deriva que en grandes es ≈ 0, **lo más probable es que no cubra costes**.

**Correlación esperada:** baja con las tres ★ (evento propio de cada empresa); algo positiva con `momentum_v1`
(las sorpresas alimentan el momentum).

**Encaje:** necesita (1) un `EventSource` de resultados en `events/`, (2) que la estrategia lo pueda leer (hoy las
estrategias no reciben eventos; se le pasaría el `EventSource` en el constructor, como el `BarReader` a momentum) y
(3) la salida por tiempo. **Recomendación:** de las últimas; solo si I2 da un universo sin supervivencia y
acciones menos líquidas, y sabiendo que los costes probablemente se lo coman.

---

## Ficha 9 — Pánico y rebote con VIX (`panic_rebound_v1`)

**Qué es:** cuando el miedo es extremo (VIX muy alto y subiendo rápido), la bolsa suele haber caído de más y
rebota en los días siguientes. Se compra el índice durante unos días.

**Lógica exacta (valores de partida):**

- Solo vota en los índices de bolsa elegidos (SPY, QQQ, IWM y similares); en el resto, abstención.
- Lee el cierre del VIX (`^VIX`, `AssetClass.INDEX`) con el `BarReader` y `as_of = now`.
- Percentil del VIX = posición del cierre de hoy entre los de las últimas `rank_window` = 500 velas (ranking
  móvil como el de Giot; 250–1000).
- **Entrada LONG:** percentil ≥ `enter_pct` = 0,90 (0,85–0,95) **y** VIX ≥ `spike_ratio` = 1,15 × su media de 10
  velas (subida rápida, como `urgency` en `events/fear.py`).
- **Mantener** mientras el percentil siga ≥ `exit_pct` = 0,60 y hasta `hold_bars` = 10 velas (5–20). Después →
  salida por tiempo (hallazgo 1).
- `strength` = clip((percentil − 0,90) / 0,09, 0, 1) × 0,5 + 0,5. `confidence` = 0,5; 0,25 si el índice está por
  debajo de su media de 200 velas desde hace más de 60 velas (mercado bajista prolongado: ahí "comprar el pánico"
  sale peor, ver Régimen).
- `min_history`: las velas del índice no importan; necesita `rank_window` velas del VIX (si no hay → abstención).
- Point-in-time: el cierre del VIX se publica a las 16:15 de Nueva York; `data/` lo fecha a las 16:00 + 60 min,
  así que no se usa antes de tiempo (lo explica `events/fear.py`).

**Datos:** VIX diario por Yahoo — **disponible** (`python -m data.ingest --symbol ^VIX ...`; C5 ya lo usa en la
rama `feat/events`, todavía no en `main`). Opcional más adelante: `^VIX3M` para ver si la curva está invertida
(sin comprobar que Yahoo lo sirva bien).

**Horizonte:** `Horizon.SHORT` (días a dos semanas).

**Régimen:** gana en picos de miedo que se deshacen (correcciones dentro de un mercado alcista). Pierde en
mercados bajistas largos en los que el VIX se queda alto semanas y el precio sigue cayendo (otoño de 2008): es
"coger un cuchillo cayendo". Los gaps de apertura en esos días hacen que el stop salte lejos.

**Evidencia:**

- Giot (S&P 100 y Nasdaq 100): cuando el VIX/VXN sube, el índice cae a la vez, pero niveles **muy altos** de
  volatilidad implícita anticipan rentabilidades positivas a corto plazo, mientras que niveles solo moderadamente
  altos dan rentabilidades poco atractivas; su conclusión es esperar a niveles extremos y operar a muy corto plazo
  ([Giot, 2005, JPM](https://ideas.repec.org/p/cor/louvrp/1848.html);
  [borrador](https://www.econbiz.de/Record/implied-volatility-indices-as-leading-indicators-of-stock-index-returns-giot-pierre/10005042796)).
- Las caídas del momentum ocurren justo en estados de "pánico" (tras caídas del mercado y con volatilidad alta),
  cuando el mercado rebota ([Daniel y Moskowitz, 2016](https://www.nber.org/papers/w20439)): el rebote existe y
  esta estrategia es la que lo aprovecha mientras `momentum_v1` y `tsmom_v1` lo sufren.
- **Caída tras publicarse:** no he encontrado un estudio que la mida para esta regla. Muestra pequeña: los
  episodios de VIX extremo son pocos y agrupados.

**Riesgos y sesgos:** percentil calculado con el futuro (usar solo velas hasta `now`); pocos episodios
independientes (estimación: 2–5 al año) → el resultado puede depender de 3 o 4 crisis; el VIX como instrumento no
se opera (solo es señal); no aplicar a cripto (el VIX es de la bolsa de EE. UU.).

**Frecuencia y costes:** pocas operaciones en ETF muy líquidos (0,22 % ida y vuelta); los costes pesan poco, el
problema es estadístico (pocas operaciones), no de costes.

**Correlación esperada:** negativa o nula con `trend_v1`/`tsmom_v1` (cuando esta compra, las de tendencia están
fuera o cortas); positiva con `mean_reversion_v1` (ρ ≈ 0,3–0,6, hipótesis: las dos compran lo sobrevendido) →
grupo de reversión. Diversifica la parte de tendencia y cubre su peor momento.

**Encaje:** `PanicReboundStrategy(reader, eligible, params=None)`: recibe `BarReader` (como `momentum_v1`) para leer
el VIX y la lista de índices en los que vota. Necesita salida por tiempo y abstención (hallazgos 1 y 2). El
instrumento VIX puede importarse de `events/fear.py` cuando C5 esté en `main`.

---

## Ficha 10 — Volatilidad objetivo / risk parity (`vol_target_v1`)

**Qué es:** no decide **qué** comprar sino **cuánto**: menos tamaño cuando el mercado está muy volátil y más
cuando está tranquilo, para que el riesgo sea más o menos constante. "Risk parity" es lo mismo aplicado a una
cartera: cada activo aporta el mismo riesgo.

**Lógica exacta (valores de partida):**

- Volatilidad realizada anualizada σ = desviación de los rendimientos diarios de `vol_window` = 20 velas (10–60)
  × √252 (√365 en cripto).
- Factor de escala = min(1, `target_vol` / σ), con `target_vol` = 10 % anual para la cartera (Harvey y otros usan
  10 %). **Sin apalancamiento** (`max_gross_exposure` ≤ 1 en `risk/`), así que el factor solo puede **reducir**.
- Risk parity entre activos: peso de cada uno ∝ 1/σᵢ, normalizado a 1.

**Lo importante (encaje):** nuestro sistema **ya hace volatilidad objetivo por operación**: `risk/` calcula la
cantidad como capital × riesgo / (precio × `stop_distance`) y el director pone `stop_distance` = 2 × ATR(14) /
precio. Más volatilidad → stop más lejos → posición más pequeña. Es decir, cada operación ya arriesga lo mismo en
dinero. Lo que **falta** es la versión a nivel de **cartera** (si todo se vuelve volátil a la vez, reducir el
riesgo total) y eso es tamaño, no un voto. Como voto, "siempre LONG con fuerza ∝ 1/σ" metería un sesgo comprador
en la votación sin aportar información de dirección. **No recomiendo hacerla como estrategia que vota.**

**Datos:** cierres diarios. **Ya los tenemos.**

**Horizonte:** `Horizon.LONG` (es una regla permanente).

**Régimen:** ayuda sobre todo en caídas con volatilidad alta (bolsa y crédito); casi neutra en bonos, divisas y
materias primas.

**Evidencia:**

- Escalar las carteras por la inversa de la varianza del mes anterior aumentó los ratios de Sharpe del mercado y
  de varios factores, porque cuando sube la volatilidad no sube igual la rentabilidad esperada
  ([Moreira y Muir, 2017](https://www.nber.org/papers/w22208)).
- En 60 activos desde 1926, el Sharpe mejora en los "activos de riesgo" (bolsa y crédito) pero apenas cambia en
  bonos, divisas y materias primas; en todos reduce los extremos (colas)
  ([Harvey y otros, 2018](https://people.duke.edu/~charvey/Research/Published_Papers/P135_The_impact_of.pdf)).
- **Crítica:** en 103 estrategias de bolsa, las versiones gestionadas por volatilidad **no** superan
  sistemáticamente a las normales, y las versiones implementables en tiempo real rinden peor que lo que sugiere el
  estudio original por inestabilidad de los parámetros
  ([Cederburg y otros, 2020](https://econpapers.repec.org/RePEc:eee:jfinec:v:138:y:2020:i:1:p:95-117)).
- Conclusión honesta: sirve sobre todo para **controlar el riesgo** (menos colas, drawdown más estable), no como
  fuente de rentabilidad.

**Riesgos y sesgos:** usar volatilidad del día actual antes del cierre; reequilibrios frecuentes que generan
costes; en caídas muy rápidas la volatilidad de 20 velas llega tarde.

**Frecuencia y costes:** depende de cada cuánto se ajuste el tamaño; ajustar solo si el factor cambia más de un
20 % (estimación razonable) para no pagar costes por ruido.

**Correlación:** no aplica (no vota).

**Encaje:** **a nivel de cartera en `risk/` o `portfolio/` (Sebastián)**: multiplicar `proposed_fraction` (o el
límite de exposición total) por el factor de escala de la cartera. La parte de Carlos sería pequeña: funciones de
volatilidad realizada en `strategies/indicators.py` y esta ficha como especificación.

---

## Ficha 11 — Estacionalidad / calendario (`seasonality_v1`)

**Qué es:** la bolsa ha subido mucho más en ciertos días del calendario que en el resto. Dos efectos con
evidencia larga: el **cambio de mes** (los últimos/primeros días del mes) y "**Sell in May**" (noviembre–abril
mejor que mayo–octubre).

**Lógica exacta (valores de partida):**

- Solo índices y ETF de bolsa; en el resto (cripto, bonos, forex) → abstención (no he encontrado evidencia fuera
  de bolsa).
- **Cambio de mes (núcleo):** ventana de 4 días = último día hábil del mes + 3 primeros del siguiente (definición de
  McConnell y Xu). Como la orden se ejecuta en la apertura siguiente, la estrategia vota **LONG desde el cierre del
  penúltimo día hábil** del mes hasta el **cierre del tercer día hábil** del mes siguiente; ahí vuelve a
  abstenerse y hace falta la salida por tiempo (hallazgo 1). `strength` = 1, `confidence` = 0,5.
- **Sell in May (secundario, opcional):** de noviembre a abril vota LONG con `strength` = 0,3; de mayo a octubre,
  abstención. Es un empujón suave, no una señal por sí sola.
- Calendario de días hábiles: los festivos de la bolsa se publican con antelación, así que **no es mirar al
  futuro**. `data/sessions.py` no tiene festivos: hace falta una lista de festivos por bolsa en config (o una
  librería de calendarios bursátiles). Sin ella, aproximar con lunes–viernes (error pequeño en meses con festivo al
  final).

**Datos:** cierres diarios + calendario de festivos. Velas: **ya las tenemos**; festivos: **faltan**.

**Horizonte:** `Horizon.SHORT` (4 días).

**Régimen:** funciona en cualquier régimen en promedio; en un mercado bajista los días de cambio de mes también
pueden ser negativos (solo son "menos malos").

**Evidencia:**

- Cambio de mes: con datos diarios de 1926 a 2005, la rentabilidad media diaria del mercado de EE. UU. en los 4
  días de cambio de mes fue 0,15 % (ponderada por capitalización), frente a ≈ 0 % el resto de días; el efecto no
  se limita a acciones pequeñas ni a fin de año, y aparece en 31 de 35 países
  ([McConnell y Xu, 2008](https://econpapers.repec.org/RePEc:taf:ufajxx:v:64:y:2008:i:2:p:49-64);
  [resumen CFA](https://rpc.cfainstitute.org/research/financial-analysts-journal/2008/equity-returns-at-the-turn-of-the-month)).
  Los primeros en documentarlo fueron Lakonishok y Smidt (1988) con el Dow Jones 1897–1986, según
  [esta versión del trabajo](https://docs.lib.purdue.edu/ciberwp/43).
- Sell in May: en 36 de 37 países, la rentabilidad de noviembre–abril fue mayor (significativamente en muchos de ellos) que la de
  mayo–octubre ([Bouman y Jacobsen, 2002](https://ideas.repec.org/a/aea/aecrev/v92y2002i5p1618-1635.html)); hay una
  revisión posterior que lo vuelve a examinar con más datos
  ([Jacobsen y Zhang, "an even bigger puzzle"](https://www.tias.edu/docs/default-source/Kennisartikelen/ssrn-id2154873.pdf)).
- **Caída tras publicarse:** McConnell y Xu muestran que el cambio de mes siguió en 1987–2005, después de publicarse
  en 1988. No he encontrado datos fiables de 2006 en adelante: **es lo primero que hay que medir** en nuestro
  backtest. Otros efectos de calendario (enero, fin de semana) se debilitaron y no los propongo.

**Riesgos y sesgos:** el mayor es la **búsqueda de patrones de calendario** (con suficientes combinaciones de días
siempre sale alguno "bueno"): solo se prueban estas dos reglas, fijadas de antemano por la literatura, y se
registran en `trial_registry`. También: cerrar en el día equivocado por un festivo mal calculado.

**Frecuencia y costes:** cambio de mes = 12 operaciones al año por ETF. Coste ≈ 12 × 0,22 % ≈ **2,6 % al año sin comisión** (≈ 3,8 % con órdenes de 2.000 USD).
Ganancia bruta histórica ≈ 4 × 0,15 % ≈ 0,6 % al mes ≈ 7 % al año (1926–2005). Con la regla de "la mitad" (≈ 3,5 %)
queda poco margen sobre 2,6–3,8 %: **los costes deciden**. Operar solo un ETF muy líquido (spread mínimo) y con
órdenes grandes para que la comisión mínima pese poco.

**Correlación esperada:** casi nula con las tres ★ (depende de la fecha, no del precio) — la que **más diversifica**
de las fáciles. Pero mientras está dentro, está comprada de mercado (beta 1).

**Encaje:** directo (`SeasonalityStrategy(params=None)`, solo usa `bars` y `now`), más abstención y salida por
tiempo.

---

## Ficha 12 — Filtro de régimen risk-on / risk-off (`regime_v1`)

**Qué es:** no opera. Detecta en qué "tiempo" está el mercado (tranquilo y alcista = risk-on; turbulento y bajista =
risk-off) y le dice al director a qué estrategias dar más peso.

**Lógica exacta (valores de partida):**

- Tres indicadores, cada uno entre −1 y +1, calculados con velas hasta `now`:
  1. Tendencia del mercado: SPY por encima (+1) o por debajo (−1) de su media de 200 velas (≈ la media de 10 meses
     de Faber).
  2. Miedo: percentil del VIX en 500 velas: < 0,5 → +1; > 0,8 → −1; entre medias, lineal.
  3. Volatilidad: volatilidad de 20 velas de SPY / la de 252: < 0,8 → +1; > 1,5 → −1; lineal entre medias.
- Puntuación de régimen = media de los tres ∈ [−1, 1]. Risk-on si > +0,33; risk-off si < −0,33; neutral en medio.
  Histéresis (igual que `fear.py`): para cambiar de régimen hay que cruzar el umbral contrario ±0,1 más allá.
- **Salida:** un `MarketEvent` de categoría `"regimen"`, con `expected_direction` LONG (risk-on), SHORT (risk-off)
  o FLAT (neutral), `impact` = |puntuación|, `instruments` = () (todo el mercado), `confidence` 0,5.
- **Uso en el director (bloque de Sebastián):** multiplicar el peso de cada grupo según el régimen, con valores en
  config: risk-on → tendencia (`trend_v1`, `momentum_v1`, `tsmom_v1`, `breakout_v1`) × 1,25 y reversión
  (`mean_reversion_v1`, `panic_rebound_v1`) × 0,75; risk-off → al revés y, además, `base_risk` × 0,5. Estos
  multiplicadores son **PROVISIONALES** y luego los sustituye el ML (ARQUITECTURA ya dice que el ML pondera "según
  el régimen de mercado": esta es esa entrada).

**Datos:** SPY y VIX diarios. **Ya los tenemos** (VIX: ver ficha 9).

**Horizonte:** `Horizon.MEDIUM` (el régimen cambia en semanas o meses).

**Régimen:** es el propio régimen. Falla en los giros: tarda en reconocer el final de una caída (la media de 200
llega tarde), justo cuando el momentum se estrella y el rebote es más fuerte.

**Evidencia:**

- Una regla de media de 10 meses aplicada desde 1900 a la bolsa de EE. UU. y desde 1973 a otras clases de activos
  mejoró la rentabilidad ajustada por riesgo y redujo los drawdowns
  ([Faber, 2007, SSRN 962461](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=962461)). Es un trabajo de un gestor,
  publicado en una revista práctica: tomarlo con cautela.
- Modelos de cambio de régimen (Markov) para turbulencia, inflación y crecimiento: una asignación dinámica según el
  régimen previsto batió a la estática **fuera de muestra**, sobre todo para quien quiere evitar grandes pérdidas
  ([Kritzman, Page y Turkington, 2012](https://econpapers.repec.org/RePEc:taf:ufajxx:v:68:y:2012:i:3:p:22-39)).
- Las caídas del momentum son en parte previsibles: ocurren tras caídas del mercado con volatilidad alta; una
  versión dinámica que ajusta la exposición al momentum según su riesgo previsto duplicó con creces el Sharpe en
  su estudio
  ([Daniel y Moskowitz, 2016](https://www.nber.org/papers/w20439);
  [resumen Chicago Booth](https://www.chicagobooth.edu/review/understanding-momentum-crashes)). Es la razón más
  sólida para este filtro: **proteger a las estrategias de tendencia de sus peores momentos**.

**Riesgos y sesgos:** doble conteo (si el filtro usa una media de 200 y la estrategia de tendencia también, se
refuerza la misma información); sobreajuste de umbrales y multiplicadores; look-ahead si el régimen se etiqueta
con datos de después (por ejemplo, ajustar un modelo de Markov con toda la serie).

**Frecuencia y costes:** no opera; no tiene costes propios. Puede aumentar la rotación de las demás si cambia de
régimen a menudo (por eso la histéresis).

**Correlación:** no aplica (no vota).

**Encaje:** **no hereda de `BaseStrategy`**. Lo natural sin tocar `core/` es que cumpla `EventSource`
(`events(as_of)`) y entregue el `MarketEvent` de régimen; el director ya recibe `events` (hoy los ignora, regla 10
de S2). Archivo propuesto: `events/regime.py` (`events/` también es de Carlos). Luego Sebastián hace que el
director lo use.

---

## Correlación: propuesta para `correlation_groups` (`config/portfolio.example.yaml`)

Los ρ son **hipótesis**; se sustituyen por los medidos en el backtest en cuanto haya votos históricos.

```yaml
correlation_groups:
  - strategies: [trend_v1, momentum_v1, tsmom_v1, breakout_v1, squeeze_v1]   # tendencia / ruptura
    rho: 0.5
  - strategies: [mean_reversion_v1, panic_rebound_v1]                         # comprar lo sobrevendido
    rho: 0.4
# seasonality_v1, earnings_v1 y pairs_v1 van solas (grupo de 1); vol_target y regime no votan.
```

---

## Propuesta concreta

### 1. Orden recomendado para implementar (mejor evidencia + más diversificación primero)

| Orden | Estrategia | Por qué en este lugar |
| --- | --- | --- |
| 1 | **`tsmom_v1`** (7) | La evidencia más larga (un siglo, muchos mercados), la más sencilla (solo `bars`), la de menos costes. Diversifica si se aplica a bonos, oro y materias primas, que hoy no cubre nadie. |
| 2 | **`seasonality_v1`** (11), solo cambio de mes | La que más diversifica (depende del calendario); evidencia de 80 años y 31 países. Riesgo: que se haya ido tras 2005 y los costes → se sabrá pronto en el backtest. |
| 3 | **`panic_rebound_v1`** (9) | Compra cuando la tendencia está fuera; cubre el peor momento del momentum. Datos ya disponibles (VIX). Pocas operaciones. |
| 4 | **`regime_v1`** (12) como `EventSource` | Protege a 1 y a las ★ de tendencia de las caídas del momentum; necesita que el director lo use (Sebastián). |
| 5 | **`breakout_v1`** (4) | Evidencia antigua y en declive, se parece a `trend_v1`; aporta poco hasta tener el resto. |
| 6 | **`earnings_v1`** (8) | Primero hace falta la fuente de resultados (Alpha Vantage, con dudas) y un universo sin supervivencia (I2). Probablemente no cubre costes en acciones grandes. |
| 7 | **`squeeze_v1`** (5) | Sin evidencia académica; mejor como variante de `breakout_v1`. |
| 8 | **`pairs_v1`** (6) | Diversificaría mucho, pero no se puede hacer bien sin cortos ni órdenes en paquete. |
| — | **`vol_target`** (10) | No es un voto: va a `risk/` o `portfolio/` (Sebastián) a nivel de cartera; por operación ya lo hacemos con el stop por ATR. |

### 2. Decisiones que necesito de Carlos y Sebastián (no las tomo yo)

1. **Salida por tiempo** (hallazgo 1): ¿se añade? Propuesta: `max_holding_bars` por estrategia en
   `config/portfolio.example.yaml` (p. ej. `seasonality_v1: 4`, `panic_rebound_v1: 10`, `earnings_v1: 20`,
   `breakout_v1: 10`), y el director propone FLAT al cumplirse si las estrategias que abrieron ya no votan a favor.
2. **Abstención** (hallazgo 2): ¿"FLAT con `confidence` 0 no cuenta en el denominador"? Sin esto, con más de 5
   grupos las estrategias especialistas no pueden abrir nunca.
3. **Cortos y órdenes en paquete** (solo para pares).
4. **Fuente de resultados** (ficha 8): ¿Alpha Vantage u otra? Habría que mirar su coste y si el estimado es el de
   aquel día (podría entrar en I5).

### 3. Cambios de `config/` que propongo (a hacer en cada bloque, no en este PR)

- `config/strategies.example.yaml`: una sección por estrategia nueva con los valores de partida de su ficha.
- `config/portfolio.example.yaml`: los `correlation_groups` de arriba (cuando existan las estrategias).
- Robustez (C6): probar cada parámetro ±20 % y buscar meseta; los rangos entre paréntesis de cada ficha son los
  razonables según la literatura.

## Bloques propuestos

Al estilo de C2 en `docs/TAREAS.md`. Todos: hereda de `BaseStrategy` (salvo los indicados), devuelve `Signal` con
motivo, parámetros en `config/strategies.example.yaml` (`params=None` = leer la config), tests con velas
sintéticas que incluyan un caso de "no mirar el futuro". El coordinador los pasará a `TAREAS.md`.

| ID | Dueño | Rama | Qué entregar |
| --- | --- | --- | --- |
| C9 | Carlos | `feat/estrategia-tsmom` | `strategies/tsmom.py` → `TimeSeriesMomentumStrategy(params=None)`, id `tsmom_v1`, horizonte LONG. Signo medio de rentabilidades a 21/63/252 velas calculadas al **último cierre de mes ya cerrado**; `strength` = \|media\|; `confidence` 0,5 (0,25 si vol 20 > 2 × vol 252). Tests: tendencia sintética al alza → LONG, a la baja → SHORT, mes sin cerrar no cambia la señal, historia < 276 → FLAT |
| C11 | Carlos | `feat/estrategia-estacionalidad` | `strategies/seasonality.py` → `SeasonalityStrategy(params=None)`, id `seasonality_v1`, SHORT. Cambio de mes (LONG del cierre del penúltimo día hábil al cierre del 3.º día hábil del mes siguiente) y Sell in May opcional (`enabled: false` por defecto, `strength` 0,3). Solo bolsa (STOCK/ETF/INDEX); resto → FLAT con `confidence` 0. Festivos: lista por bolsa en config (`holidays`), lunes–viernes si falta. Tests: fechas de ejemplo dentro y fuera de la ventana, mes con festivo al final, cripto → FLAT |
| C12 | Carlos | `feat/estrategia-panico` | `strategies/panic_rebound.py` → `PanicReboundStrategy(reader, eligible, params=None)`, id `panic_rebound_v1`, SHORT. Lee `^VIX` con el `BarReader` (`as_of=now`); percentil en 500 velas ≥ 0,90 y VIX ≥ 1,15 × media 10 → LONG; mantener con percentil ≥ 0,60 hasta 10 velas; activo fuera de `eligible` o sin VIX suficiente → FLAT con `confidence` 0. Tests con un lector falso: VIX en pico → LONG, VIX normal → FLAT, lector que devuelve velas futuras → `LookAheadError` |
| C13 | Carlos | `feat/events-regimen` | `events/regime.py` → `RegimeEventSource(reader, market, vix, params=None)` cumple `EventSource`; `MarketEvent` categoría `"regimen"` según la ficha 12 (tendencia 200, percentil VIX, ratio de volatilidad; histéresis; sin estado). Parámetros en `config/events.example.yaml`, sección `regime_v1`, PROVISIONALES. Tests: mercado alcista tranquilo → LONG, caída con VIX alto → SHORT, oscilación alrededor del umbral no cambia de régimen cada día |
| C20 | Carlos | `feat/estrategia-ruptura` | `strategies/breakout.py` → `BreakoutStrategy(params=None)`, id `breakout_v1`, SHORT. Rango de 20 velas **anteriores**, consolidación ≤ 5 × ATR(14), volumen ≥ 1,5 × media 20; mantener hasta 10 velas por encima del nivel; ruptura fallida → SHORT 0,5. Modo opcional `trigger: squeeze` (ficha 5) para probar la compresión sin otra clase. Tests: ruptura con y sin volumen, rango ancho → FLAT, la vela actual no entra en el rango |
| C10 + C21 | Carlos | `feat/events-resultados` + `feat/estrategia-resultados` | **Solo cuando I2/I5 decidan la fuente.** `events/earnings.py` → `EarningsEventSource` (resultados con hora de publicación point-in-time: post-market = conocido al día siguiente) y `strategies/earnings.py` → `EarningsStrategy(events, params=None)`, id `earnings_v1`, SHORT, según la ficha 8. Tests: resultado publicado después del cierre no se usa ese día |
| C22 | Carlos | `feat/estrategia-pares` | **Bloqueado** hasta decidir cortos y órdenes en paquete. `strategies/pairs.py` → `PairsStrategy(reader, pairs, params=None)`, id `pairs_v1`, según la ficha 6 (β y prueba re-estimados cada 63 velas solo con pasado) |
| S9 | Sebastián | `feat/director-v2` | En `portfolio/`: (a) salida por tiempo `max_holding_bars` por estrategia; (b) abstención si se decide (FLAT con `confidence` 0 fuera del denominador); (c) usar el evento `"regimen"` para multiplicar pesos de grupo y `base_risk` (multiplicadores PROVISIONALES en `config/portfolio.example.yaml`); (d) nuevos `correlation_groups`. Avisar en el PR del cambio de la regla (1) de S2 |
| S10 | Sebastián | `feat/vol-objetivo` | Volatilidad objetivo de cartera (ficha 10): factor min(1, 10 % / vol realizada de la cartera en 20 velas) aplicado al riesgo por operación o a la exposición total, en `risk/` (determinista). Tests: cartera volátil → tamaños menores; nunca > 1 |

Notas: IDs según `docs/TAREAS.md` (Etapa 2b). Las fichas 5 y 10 no tienen bloque propio de estrategia a propósito
(5 va dentro de C20; 10 va a S10).

## Fuentes

- McLean, R. D. y Pontiff, J. (2016), "Does Academic Research Destroy Stock Return Predictability?", *Journal of
  Finance* 71(1): https://econpapers.repec.org/RePEc:bla:jfinan:v:71:y:2016:i:1:p:5-32
- Brock, W., Lakonishok, J. y LeBaron, B. (1992), "Simple Technical Trading Rules and the Stochastic Properties of
  Stock Returns", *Journal of Finance* 47(5): https://econpapers.repec.org/RePEc:bla:jfinan:v:47:y:1992:i:5:p:1731-64
- Sullivan, R., Timmermann, A. y White, H. (1999), "Data-Snooping, Technical Trading Rule Performance, and the
  Bootstrap", *Journal of Finance* 54(5): https://econpapers.repec.org/RePEc:bla:jfinan:v:54:y:1999:i:5:p:1647-1691 ·
  versión abierta: https://www.fmg.ac.uk/sites/default/files/2020-11/dp303.pdf
- Park, C.-H. e Irwin, S. H. (2007), "What Do We Know About the Profitability of Technical Analysis?", *Journal of
  Economic Surveys* 21(4): https://econpapers.repec.org/RePEc:bla:jecsur:v:21:y:2007:i:4:p:786-826
- Gervais, S., Kaniel, R. y Mingelgrin, D. (2001), "The High-Volume Return Premium", *Journal of Finance* 56(3):
  https://sites.duke.edu/sgervais/?p=64
- Harvey, C. R. y otros (2018), "The Impact of Volatility Targeting", *Journal of Portfolio Management* 45(1):
  https://people.duke.edu/~charvey/Research/Published_Papers/P135_The_impact_of.pdf · resumen:
  https://www.man.com/insights/the-impact-of-volatility-targeting
- TradingView (blog, sin revisión académica), "Buy the Panic: What 20 Million Bollinger Tests Found":
  https://www.tradingview.com/chart/ES1!/FwfqO55g-Buy-the-Panic-What-20-Million-Bollinger-Tests-Found/
- Gatev, E., Goetzmann, W. y Rouwenhorst, K. G. (2006), "Pairs Trading: Performance of a Relative-Value Arbitrage
  Rule", *Review of Financial Studies* 19(3): https://econpapers.repec.org/RePEc:oup:rfinst:v:19:y:2006:i:3:p:797-827 ·
  NBER: https://nber.org/papers/w7032
- Do, B. y Faff, R. (2010), "Does Simple Pairs Trading Still Work?", *Financial Analysts Journal* 66(4):
  https://ideas.repec.org/a/taf/ufajxx/v66y2010i4p83-95.html ·
  https://rpc.cfainstitute.org/en/research/financial-analysts-journal/2010/does-simple-pairs-trading-still-work
- Do, B. y Faff, R. (2012), "Are Pairs Trading Profits Robust to Trading Costs?", *Journal of Financial Research*
  35(2): https://strathprints.strath.ac.uk/id/eprint/41722
- Moskowitz, T., Ooi, Y. H. y Pedersen, L. H. (2012), "Time Series Momentum", *Journal of Financial Economics*
  104(2): https://econpapers.repec.org/RePEc:eee:jfinec:v:104:y:2012:i:2:p:228-250 · SSRN:
  https://papers.ssrn.com/abstract=2089463
- Hurst, B., Ooi, Y. H. y Pedersen, L. H. (2017), "A Century of Evidence on Trend-Following Investing", *Journal of
  Portfolio Management*: https://www.aqr.com/insights/research/journal-article/a-century-of-evidence-on-trend-following-investing
- Huang, D., Li, J., Wang, L. y Zhou, G. (2020), "Time Series Momentum: Is It There?", *Journal of Financial
  Economics* 135(3): https://econpapers.repec.org/RePEc:eee:jfinec:v:135:y:2020:i:3:p:774-794
- Liu, Y. y Tsyvinski, A. (2021), "Risks and Returns of Cryptocurrency", *Review of Financial Studies* 34(6):
  https://econpapers.repec.org/RePEc:oup:rfinst:v:34:y:2021:i:6:p:2689-2727.
- Daniel, K. y Moskowitz, T. (2016), "Momentum Crashes", *Journal of Financial Economics* 122(2):
  https://www.nber.org/papers/w20439 · resumen: https://www.chicagobooth.edu/review/understanding-momentum-crashes
- Chordia, T., Goyal, A., Sadka, G., Sadka, R. y Shivakumar, L. (2009), "Liquidity and the
  Post-Earnings-Announcement Drift", *Financial Analysts Journal* 65(4):
  https://econpapers.repec.org/RePEc:taf:ufajxx:v:65:y:2009:i:4:p:18-32
- Martineau, C. (2022), "Rest in Peace Post-Earnings Announcement Drift", *Critical Finance Review* 11(3-4):
  https://econpapers.repec.org/RePEc:now:jnlcfr:104.00000122
- UCLA Anderson Review (2025), "Is Post-Earnings Announcement Drift a Thing? Again?":
  https://anderson-review.ucla.edu/is-post-earnings-announcement-drift-a-thing-again
- Alpha Vantage, función `EARNINGS` (consultada el 5/12/2026 con el símbolo IBM a través del conector del proyecto;
  campos `reportedDate`, `reportedEPS`, `estimatedEPS`, `surprise`, `surprisePercentage`, `reportTime`).
- Giot, P. (2005), "Relationships Between Implied Volatility Indexes and Stock Index Returns", *Journal of Portfolio
  Management* 31(3): https://ideas.repec.org/p/cor/louvrp/1848.html · borrador de 2002:
  https://www.econbiz.de/Record/implied-volatility-indices-as-leading-indicators-of-stock-index-returns-giot-pierre/10005042796
- Moreira, A. y Muir, T. (2017), "Volatility-Managed Portfolios", *Journal of Finance* 72(4):
  https://www.nber.org/papers/w22208
- Cederburg, S., O'Doherty, M., Wang, F. y Yan, X. (2020), "On the Performance of Volatility-Managed Portfolios",
  *Journal of Financial Economics* 138(1): https://econpapers.repec.org/RePEc:eee:jfinec:v:138:y:2020:i:1:p:95-117
- McConnell, J. y Xu, W. (2008), "Equity Returns at the Turn of the Month", *Financial Analysts Journal* 64(2):
  https://econpapers.repec.org/RePEc:taf:ufajxx:v:64:y:2008:i:2:p:49-64 · versión de trabajo:
  https://docs.lib.purdue.edu/ciberwp/43
- Bouman, S. y Jacobsen, B. (2002), "The Halloween Indicator, 'Sell in May and Go Away': Another Puzzle",
  *American Economic Review* 92(5): https://ideas.repec.org/a/aea/aecrev/v92y2002i5p1618-1635.html
- Jacobsen, B. y Zhang, C. Y. (2012), "The Halloween indicator, 'Sell in May and go Away': an even bigger puzzle" (SSRN 2154873):
  https://www.tias.edu/docs/default-source/Kennisartikelen/ssrn-id2154873.pdf
- Faber, M. (2007, actualizado 2013), "A Quantitative Approach to Tactical Asset Allocation", *Journal of Wealth
  Management* (SSRN 962461): https://papers.ssrn.com/sol3/papers.cfm?abstract_id=962461
- Kritzman, M., Page, S. y Turkington, D. (2012), "Regime Shifts: Implications for Dynamic Strategies", *Financial
  Analysts Journal* 68(3): https://econpapers.repec.org/RePEc:taf:ufajxx:v:68:y:2012:i:3:p:22-39
- Costes de ida y vuelta: `docs/investigacion/I1_costes_ibkr.md` (rama `docs/investigacion-I1`).
