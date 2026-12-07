# I3 — Parámetros de las 3 estrategias ★: qué dice la evidencia y qué rangos probar

> **Para qué sirve:** dar a `validation/robustness.py` (bloque C6) un punto de partida y una rejilla de parámetros
> con fuente. **No cambia `config/strategies.example.yaml`**: los valores solo se cambian cuando pasen la
> validación (walk-forward, CPCV, Sharpe deflactado y meseta).
>
> Idea clave para principiantes: buscamos **mesetas, no picos**. Un parámetro bueno funciona parecido en un
> intervalo amplio (p. ej. medias de 100 a 200 velas). Si solo funciona con 137 exacto, es ruido.

## 0. Resumen en 6 líneas

1. **Tendencia** (cruce de medias + Donchian): la evidencia más sólida está en horizontes de **3 a 12 meses**;
   nuestra media lenta de 50 velas es corta y opera ~1,7 veces más que una de 100. Propuesta: probar **20/100**.
2. **Reversión** (RSI + Bollinger): la evidencia académica es **débil y se la comen los costes** en acciones
   pequeñas. Solo tiene sentido en activos muy líquidos (ETF, grandes empresas). Los umbrales son **muy
   sensibles**: RSI 25/75 opera 3 veces menos que 30/70, y 35/65 el doble.
3. El **filtro de Kaufman** con ventana 50 y umbral 0,5 **casi nunca actúa** (sobre ruido puro solo pasa del 0,5
   en el 0,5 % de las velas). Propuesta: umbral **0,30**.
4. **Momentum relativo**: el estándar de la literatura es **12 meses saltando el último** (252/21); nuestro 126/21
   está dentro de la meseta pero es la parte menos robusta. Propuesta: probar **252/21**.
5. Problema de diseño: momentum **vota cada vela**; con el umbral exacto del 30 % entra y sale del grupo ~5 veces
   al año por activo, frente a ~1 si se revisara cada mes. Hace falta **histéresis** (bloque propuesto).
6. Todas las anomalías publicadas pierden fuerza: de media **−58 % tras publicarse** (McLean y Pontiff). Hay que
   esperar menos de lo que dicen los artículos.

## 1. Qué parámetros tenemos hoy

Leídos de `config/strategies.example.yaml` y del código de `strategies/`:

| Estrategia | Parámetro | Valor | Qué hace |
| --- | --- | --- | --- |
| `trend_v1` | `fast_ma` / `slow_ma` | 20 / 50 | Dirección = signo de (media rápida − lenta) |
| | `donchian_window` | 20 | Canal de máximos/mínimos (solo cambia la `confidence`) |
| | `min_gap` | 0,002 | Separación mínima entre medias para votar; si no, FLAT |
| | `full_gap` | 0,05 | Separación con la que `strength` = 1 (solo escala) |
| `mean_reversion_v1` | `rsi_period` | 14 | RSI de Wilder |
| | `rsi_oversold` / `rsi_overbought` | 30 / 70 | Umbrales de extremo |
| | `bb_window` / `bb_std` | 20 / 2,0 | Bandas de Bollinger (desviación poblacional) |
| | `trend_window` / `max_efficiency` | 50 / 0,5 | Si la eficiencia de Kaufman ≥ umbral → FLAT |
| `momentum_v1` | `lookback` / `skip` | 126 / 21 | Rentabilidad de ~6 meses sin el último mes |
| | `top_fraction` / `bottom_fraction` | 0,3 / 0,3 | 30 % mejor → LONG; 30 % peor → SHORT |
| | `min_universe` / `full_universe` | 3 / 10 | Mínimo de activos para comparar / con cuántos la `confidence` llega a 0,5 |

Recordatorio de costes (investigación I1, rama `docs/investigacion-I1`, aún no en `main`): una ida y vuelta en una
acción de EE. UU. cuesta **≈ 0,52 % con órdenes de 1.000 USD y ≈ 0,42 % con 2.000 USD**; en ETF, con sus valores,
≈ 0,42 % / 0,32 %; en cripto, ≈ 0,76 % (0,18 % de comisión + 0,10 % de medio spread + 0,10 % de slippage, por lado).
En este documento uso **0,5 %** como coste redondo de referencia para acciones.

## 2. Cuánto opera cada parámetro (simulación propia)

Para saber qué parámetros hacen que los costes se coman la ventaja, medí **cuántas entradas genera cada
configuración sobre paseos aleatorios** (precios sin ninguna ventaja: solo mide la rotación). Es una cota útil:
en mercados reales con tendencias limpias hay algo menos de ruido, pero el orden de magnitud se mantiene. Además,
el director (`portfolio/`) no entra en todas las señales, así que esto es un **máximo** por estrategia. El
script está en el anexo (numpy, semilla fija, ~8 años de velas diarias por serie).

**Tendencia** — entradas LONG por activo y año (= idas y vueltas si solo hay largos, como hoy con
`allow_short: false`). Casi no depende de la volatilidad (1 % o 3 % diario dan lo mismo):

| Medias | Entradas/año | Coste anual a 0,5 % | En cripto a 0,76 % |
| --- | --- | --- | --- |
| 5/20 | 7,8 | ≈ 3,9 % | ≈ 5,9 % |
| 10/50 | 3,3 | ≈ 1,7 % | ≈ 2,5 % |
| **20/50 (hoy)** | 2,7 | ≈ 1,4 % | ≈ 2,1 % |
| 20/100 | 1,6 | ≈ 0,8 % | ≈ 1,2 % |
| 50/200 | 0,7 | ≈ 0,4 % | ≈ 0,5 % |

**Reversión** — entradas (LONG + SHORT) por activo y año, volatilidad 1 % diaria:

| Configuración | Entradas/año |
| --- | --- |
| **RSI14 30/70, BB20 2σ, ER50 < 0,5 (hoy)** | 4,2 |
| ídem sin filtro de Kaufman (umbral 1,0) | 4,2 ← el filtro no hace nada |
| ídem con ER50 < 0,3 | 3,2 |
| RSI14 **25/75** | 1,4 |
| RSI14 **35/65** | 8,5 |
| BB **1,6σ** / **2,4σ** | 6,1 / 1,8 |
| RSI5 20/80 | 9,2 |
| RSI2 10/90 (estilo Connors) | 12,4 → ≈ 6 % de coste anual en acciones |

**Momentum** — entradas en el 30 % mejor por activo y año (universo de 20 activos):

| Lookback / skip | Votando cada vela (hoy) | Revisando cada 21 velas |
| --- | --- | --- |
| 21 / 0 | 12,1 | 2,5 |
| 63 / 21 | 6,9 | 1,3 |
| **126 / 21 (hoy)** | 4,9 (≈ 2,5 % de coste anual) | 0,9 |
| 252 / 21 | 3,9 | 0,8 |

**Eficiencia de Kaufman en ruido puro** (paseo aleatorio): la mediana baja con la ventana (≈ 1/√ventana):

| Ventana | Mediana | Percentil 90 | Percentil 99 | % de velas con ER ≥ 0,5 | % con ER ≥ 0,3 |
| --- | --- | --- | --- | --- | --- |
| 10 | 0,28 | 0,65 | 0,91 | 22 % | 47 % |
| 20 | 0,20 | 0,47 | 0,70 | 7,6 % | 30 % |
| **50 (hoy)** | 0,12 | 0,30 | 0,46 | **0,5 %** | 9,9 % |
| 100 | 0,09 | 0,21 | 0,33 | 0,0 % | 2,1 % |

Conclusión: **ventana y umbral van juntos**. Con 50 velas, 0,5 solo lo alcanza una tendencia muy fuerte.

## 3. Estrategia ★1 — seguimiento de tendencia (`trend_v1`)

**Evidencia.**
- Brock, Lakonishok y LeBaron (1992) probaron cruces de medias y rupturas de rango en el Dow Jones de 1897 a 1986:
  las señales de compra dieron más rentabilidad y menos volatilidad que las de venta. Sus reglas usaban una media
  corta de 1 a 5 días y una larga de **50, 150 o 200 días**, con y sin una banda del **1 %** (sin señal si las
  medias están a menos del 1 %), y rupturas de máximos/mínimos de **50, 150 y 200 días**.
- Sullivan, Timmermann y White (1999) repitieron el estudio con 7.846 reglas corrigiendo la "búsqueda de datos":
  la mejor regla seguía siendo significativa hasta 1986, pero **de 1987 a 1996 no**: la regla elegida con datos
  hasta 1986 (una media de 5 días) ganó un 2,8 % anual sin significación, y en futuros del S&P 500 ninguna regla
  batió al índice. Lección: en índices bursátiles muy líquidos, el cruce de medias a corto plazo **ha dejado de
  funcionar**.
- Moskowitz, Ooi y Pedersen (2012), con 58 futuros (índices, divisas, materias primas, bonos): la rentabilidad
  pasada de **1 a 12 meses** predice la siguiente y luego revierte en parte. Probaron horizontes de 1 a 48 meses;
  la mejor combinación fue 12 meses mirando atrás y 1 de mantenimiento, pero casi toda la zona de 1–12 meses da
  resultados significativos: **es una meseta**, que se cae a partir de 24 meses.
- Hurst, Ooi y Pedersen (2017) lo extienden a 67 mercados desde 1880 combinando señales de **1, 3 y 12 meses**:
  funciona en cada década.
- Faber (2007): una sola media de **10 meses** (~210 sesiones) como filtro en varias clases de activos.
- Zakamulin (2014): probado fuera de muestra y con costes realistas, el rendimiento de las reglas de medias y
  momentum en el mercado de EE. UU. está **muy exagerado** en los backtests; la mejora neta frente a comprar y
  mantener es pequeña.
- En cripto, Detzel y coautores (2021) encuentran que el cociente precio/media móvil predice la rentabilidad diaria
  de bitcoin dentro y fuera de muestra (y en acciones pequeñas y difíciles de valorar).
- Canal Donchian: la práctica más citada son las "Tortugas" (sistema 1: ruptura de **20** días; sistema 2: de **55**
  días), fuente de practicantes, no académica.

**Qué significa para nuestros parámetros.**
- `slow_ma`: la meseta documentada está en **100–200 velas** (5–10 meses); 50 está en el borde corto, que es la
  zona que STW vio desaparecer y la que más opera (tabla §2). Propongo **100** y comprobar que 50 y 200 no se
  hunden.
- `fast_ma`: 10–50 velas. Mantener **20**. Con medias de 1 a 5 (las de BLL) se opera mucho más.
- `donchian_window`: solo cambia la `confidence`; conviene que mida un horizonte parecido al de la media lenta.
  Propongo **50** (entre el 55 de las Tortugas y el 50 de BLL); rango 20–100.
- `min_gap`: BLL usó 0 y 1 %. En la simulación, pasar de 0,2 % a 1 % solo quita ~10 % de entradas (estimación aparte: el script del anexo fija `min_gap` = 0,002): **poco
  sensible**. Mantener **0,002** y probar 0 / 0,005 / 0,01.
- `full_gap`: solo escala `strength`; no hay literatura. Mantener 0,05. Nota: una separación del 5 % no significa lo
  mismo en un bono que en bitcoin; ver "Bloques propuestos" (normalizar por volatilidad, como hace MOP con su
  escalado por volatilidad).
- **Cuándo deja de funcionar:** mercados laterales con giros bruscos (muchas señales falsas), índices muy líquidos
  a corto plazo (STW, Zakamulin), y con medias cortas los costes (5/20 ≈ 4 % al año solo en costes).

## 4. Estrategia ★2 — reversión a la media (`mean_reversion_v1`)

**Evidencia.**
- RSI: Wilder (1978) propuso **14** periodos y los niveles **70/30**; son convenciones, no óptimos medidos.
- Bollinger: él mismo dice que 20 periodos y 2 desviaciones son valores por defecto, que por debajo de 10 periodos
  no funciona bien, y que si se cambia la ventana hay que mover las desviaciones (**1,9 con 10 periodos, 2,1 con
  50**).
- Estudios académicos: Wong, Manzur y Chew (2003) encuentran operaciones rentables con RSI y medias en la bolsa de
  Singapur durante 21 años. Lento, Gradojevic y Wright (2007): tras costes, las **bandas de Bollinger no baten**
  a comprar y mantener. La evidencia es **escasa y mezclada**.
- La anomalía académica más cercana es la "reversión a corto plazo" (lo que más cayó el último mes sube). Novy-Marx
  y Velikov (2016): en su versión mensual rota ~91 % al mes, gana 0,37 % bruto al mes y cuesta ~1,65 % al mes:
  **neto, −1,28 % al mes**. De Groot, Huij y Zhou (2012) muestran que solo sobrevive a los costes **en las acciones
  más grandes** y construyendo la cartera para rotar menos.
- Práctica: Connors y Alvarez popularizaron el **RSI de 2 periodos** (comprar con RSI2 < 10 o < 5) **solo si el
  precio está por encima de su media de 200 días**, saliendo al cruzar la media de 5. Es decir, compran caídas
  **a favor** de la tendencia larga, no en mercado sin tendencia como hace nuestro filtro.
- Kaufman definió la eficiencia (|cambio neto| / camino recorrido) con **10** periodos en su media adaptativa.

**Qué significa para nuestros parámetros.**
- **Costes primero.** Con 4,2 entradas al año por activo y 0,5 % por ida y vuelta, cada operación tiene que ganar de
  media **más de 0,5 % bruto** solo para empatar. I1 ya avisó de que una reversión que gane 0,5 % por operación no
  tiene ventaja. **Recomendación: limitar esta estrategia a ETF y acciones grandes** (donde la ida y vuelta baja a
  ≈ 0,3 %), no a acciones pequeñas.
- `rsi_period`: mantener **14** (rango 10–20). RSI 2–5 multiplica por 2–3 las operaciones (≈ 6 % de coste anual en
  acciones con RSI2); si se prueba, que sea como **estrategia aparte y solo en ETF**, y contando cada prueba en el
  registro de pruebas (Sharpe deflactado).
- `rsi_oversold`/`rsi_overbought`: mantener **30/70**. Son **muy sensibles** (1,4 → 4,2 → 8,5 entradas al año con
  25/75, 30/70, 35/65). Con pocas operaciones el Sharpe de cada variante es muy ruidoso: la prueba de meseta debe
  mirar también el **nº de operaciones**. Moverlos siempre en espejo (25/75, 35/65).
- `bb_window`: **20** (rango 10–50 según Bollinger). `bb_std`: **2,0** (rango 1,6–2,4; también sensible: 6,1 → 1,8
  entradas al año). Si cambia la ventana, mover la desviación como dice Bollinger.
- `trend_window` / `max_efficiency`: con 50 y 0,5 el filtro **no filtra** (§2). Propongo **0,30** con ventana 50
  (≈ percentil 90 del ruido: bloquea solo cuando la tendencia es claramente más limpia que el azar). Equivalente:
  ventana 20 con 0,45. Hipótesis a validar, no hay estudio académico sobre este umbral.
- **Cuándo deja de funcionar:** en tendencias fuertes (lo "sobrevendido" sigue cayendo), en crisis (las caídas se
  encadenan) y siempre que los costes por operación se acerquen a la ganancia media.

## 5. Estrategia ★3 — momentum relativo (`momentum_v1`)

**Evidencia.**
- Jegadeesh y Titman (1993): en acciones de EE. UU. (1965–1989), comprar ganadores y vender perdedores de los
  **3 a 12 meses** anteriores rinde durante 3–12 meses; la cartera de 6 meses/6 meses ganó ≈ **1 % al mes**. Dejaron
  **una semana** de hueco entre la medición y la compra para evitar la reversión a muy corto plazo. Parte de la
  ganancia se pierde en los dos años siguientes.
- Jegadeesh y Titman (2001): siguió funcionando en los años 90, **después** de publicarse.
- Asness, Moskowitz y Pedersen (2013): el momentum funciona en **8 mercados y clases de activos** (acciones de
  EE. UU., Reino Unido, Europa y Japón, índices de países, bonos, divisas y materias primas) con la **misma señal:
  12 meses saltando el último** y dividiendo en **tercios** (≈ nuestro 30 %).
- Novy-Marx (2012): lo que más predice es la rentabilidad de hace **12 a 7 meses**, no la reciente. Un lookback de 6
  meses deja fuera justo esa parte.
- Moskowitz, Ooi y Pedersen (2012): en futuros, el retorno de 12 meses es el mejor predictor (ver §3).
- Cripto: Liu, Tsyvinski y Wu (2022) encuentran momentum transversal a horizontes **de 1 a 4 semanas** (≈ 3 % a la
  semana de diferencia entre ganadores y perdedores en su muestra). Los 126 días de acciones no se trasladan a cripto.
- Costes: Novy-Marx y Velikov (2016) miden el momentum de acciones con rotación ≈ 35 % al mes, 1,33 % bruto y
  0,65 % de costes al mes → **0,68 % neto**. Con una **regla de histéresis** (entrar en el 10 % mejor, no vender
  hasta salir del 20 %) la rotación baja al 19 % y el neto sube a 0,85 %: es la mejora más eficaz que encuentran.
  Lesmond, Schill y Zhou (2004) sostienen que en acciones pequeñas los costes se comen casi todo el momentum.
- Riesgo: Daniel y Moskowitz (2016): el momentum sufre **"crashes"** tras caídas de mercado con volatilidad alta,
  cuando los perdedores rebotan (p. ej. 2009). Afecta sobre todo a la pata corta, que hoy no operamos
  (`allow_short: false`).

**Qué significa para nuestros parámetros.**
- `lookback`: la meseta es **63–252 velas**; propongo **252** (el estándar de AMP, MOP y Novy-Marx) y comprobar 126.
  Aviso: exige 274 velas de historia antes de votar (más de un año).
- `skip`: **21** (AMP). JT usaron 5 (una semana): probar 5–25. En cripto, **0**.
- `top_fraction`/`bottom_fraction`: **0,3** (tercios de AMP). JT usaron deciles, que exigen universos grandes; con
  10–30 activos, 0,25–0,35.
- `min_universe`/`full_universe`: no son parámetros de ventaja sino de fiabilidad; **dejarlos fuera de la rejilla**.
- **Rotación:** al votar cada vela con un corte exacto, un activo cerca del percentil 70 entra y sale continuamente
  (4,9 entradas al año frente a 0,9 si se revisara mensualmente). El director amortigua algo (solo cierra con
  puntuación en contra > 0,2), pero lo correcto es la histéresis de Novy-Marx y Velikov (bloque propuesto).
- **Cuándo deja de funcionar:** rebotes tras crisis (Daniel y Moskowitz), universos pequeños (el ranking es ruido),
  y en acciones pequeñas por costes.

## 6. Caída tras la publicación y sesgos

- McLean y Pontiff (2016), 97 predictores de rentabilidad: **−26 % fuera de la muestra original** (sesgo de
  búsqueda) y **−58 % tras publicarse** (el mercado aprende). Las que más ganaban en el artículo son las que más caen.
- Chordia, Subrahmanyam y Tong (2014): desde la decimalización (2001) la rentabilidad media de las anomalías
  conocidas en EE. UU. **se ha reducido aproximadamente a la mitad**.
- STW (1999) y Zakamulin (2014): las reglas técnicas pierden casi toda su ventaja fuera de muestra.
- Consecuencias prácticas: (1) cualquier rentabilidad de la literatura se divide por ~2 antes de compararla con los
  costes; (2) **cada variante que probemos cuenta como una prueba más** en `trial_registry.py` y endurece el Sharpe
  deflactado: la rejilla debe ser pequeña y decidida antes de mirar resultados; (3) la meseta se comprueba en
  walk-forward, no en todo el histórico.

## 7. Riesgo de diseño visto (no es un parámetro)

`mean_reversion_v1` es de horizonte SHORT (el Monte Carlo del director simula 5 velas), pero **no hay salida por
tiempo**: cuando el RSI se normaliza, la estrategia vota FLAT (que cuenta 0) y la posición solo se cierra si la
puntuación conjunta va en contra más de `exit_threshold` (0,2) o salta el stop. Una compra de reversión puede
quedarse abierta semanas sostenida por los votos de tendencia/momentum, y los resultados de la reversión quedarían
mezclados con los de otras estrategias. Lo dejo como bloque propuesto para el dueño de `portfolio/`.

## Propuesta concreta

**No tocar `config/strategies.example.yaml` todavía.** Que la validación (C4 + C6) pruebe estos valores; si pasan,
se cambian.

Rejilla para `validation/robustness.py`: **"±"** = pasos relativos que usa hoy `parameter_plateau` (−20, −10, +10,
+20 % y combinaciones conjuntas dentro de ±20 %). **"Meseta amplia"** = valores sueltos a comprobar además (si el
resultado se hunde en ellos, la meseta es estrecha). Las ventanas se redondean a enteros.

| Estrategia | Parámetro | Hoy | **Por defecto a validar** | Rejilla ± | Meseta amplia | Fuente |
| --- | --- | --- | --- | --- | --- | --- |
| trend_v1 | `fast_ma` | 20 | **20** | ±20 % (16–24) | 10, 50 | BLL; MOP (1–12 meses); Tortugas (20) |
| trend_v1 | `slow_ma` | 50 | **100** | ±20 % (80–120) | 50, 150, 200 | BLL (150/200); Faber (10 meses); MOP; costes §2 |
| trend_v1 | `donchian_window` | 20 | **50** | ±20 % (40–60) | 20, 100 | BLL (50–200); Tortugas (20/55) |
| trend_v1 | `min_gap` | 0,002 | **0,002** | absoluto: 0 / 0,005 / 0,01 | — | BLL (banda 0 y 1 %); §2 (poco sensible) |
| trend_v1 | `full_gap` | 0,05 | **0,05** | ±20 % | — | Sin fuente: solo escala `strength` |
| mean_reversion_v1 | `rsi_period` | 14 | **14** | ±20 % (11–17) | 10, 20 | Wilder (14) |
| mean_reversion_v1 | `rsi_oversold` / `rsi_overbought` | 30/70 | **30/70** | **en espejo, absoluto**: 25/75, 35/65 | — | Wilder; §2 (muy sensible) |
| mean_reversion_v1 | `bb_window` | 20 | **20** | ±20 % (16–24) | 10 (con 1,9σ), 50 (con 2,1σ) | Bollinger |
| mean_reversion_v1 | `bb_std` | 2,0 | **2,0** | ±20 % (1,6–2,4) | — | Bollinger; §2 (sensible) |
| mean_reversion_v1 | `trend_window` | 50 | **50** | ±20 % (40–60) | 20 (con umbral 0,45) | Kaufman (10 en KAMA); §2 |
| mean_reversion_v1 | `max_efficiency` | 0,5 | **0,30** | ±20 % (0,24–0,36) | 0,5 (hoy) | Simulación §2 (0,5 casi nunca actúa) |
| momentum_v1 | `lookback` | 126 | **252** | ±20 % (202–302) | 126, 63 | AMP (12-1); MOP (12); Novy-Marx (12-7); JT (3–12) |
| momentum_v1 | `skip` | 21 | **21** | ±20 % (17–25) | 5 | AMP (1 mes); JT (1 semana) |
| momentum_v1 | `top_fraction` / `bottom_fraction` | 0,3 | **0,3** | ±20 % (0,24–0,36) | — | AMP (tercios) |
| momentum_v1 | `min_universe` / `full_universe` | 3 / 10 | **3 / 10** | **fuera de la rejilla** | — | No son parámetros de ventaja |
| momentum_v1 (cripto) | `lookback` / `skip` | — | **21 / 0** (velas diarias) | ±20 % solo `lookback` (17–25); `skip` fijo en 0 (fuera de la rejilla) | 7, 28 | Liu, Tsyvinski y Wu (1–4 semanas) |

Además:
- **Reversión solo en ETF y acciones grandes** hasta que se demuestre ventaja neta (NMV, de Groot, costes de I1).
- En la prueba de meseta, informar del **nº de operaciones** de cada variante, no solo del Sharpe (§2: los
  umbrales de la reversión cambian las operaciones ×6).
- Rejilla pequeña y fijada **antes** de mirar resultados; todas las variantes al registro de pruebas.

## Bloques propuestos

(Para que el coordinador los pase a `docs/TAREAS.md`; IDs de `docs/TAREAS.md`, Etapa 2b.)

| ID | Dueño | Rama | Qué entregar |
| --- | --- | --- | --- |
| C8 | Carlos (`strategies/`) | `feat/estrategias-v2` | Nuevas versiones sin tocar las v1 (para que los backtests de v1 sigan siendo reproducibles): (a) **parámetros por clase de activo** en `config/strategies.example.yaml` (p. ej. `momentum_v1.crypto: {lookback: 21, skip: 0}`), leídos según `Instrument.asset_class`; (b) **histéresis** en `momentum_v2`: entrar en el `top_fraction` y seguir votando LONG hasta salir de un `hold_fraction` más amplio (p. ej. 0,5), según Novy-Marx y Velikov; (c) `trend_v2` con la separación de medias **dividida por la volatilidad** (ATR o desviación de retornos) en vez de `full_gap` fijo. Tests con velas sintéticas |
| C7 | Carlos (`validation/`) | `feat/validation-rejilla` | En `parameter_plateau`: pasos **absolutos** por parámetro (para `min_gap` y umbrales de RSI), parámetros **en espejo** (`rsi_overbought = 100 − rsi_oversold`) y lista de parámetros excluidos (`min_universe`, `full_universe`); añadir el nº de operaciones de cada variante al resultado |
| S9 | Sebastián (`portfolio/`) | `feat/director-v2` | Salida por tiempo: si una posición supera k × el horizonte de las señales con que se abrió (p. ej. 2 × 5 velas para SHORT) y esas estrategias ya votan FLAT, proponer FLAT. Parámetro en `config/portfolio.example.yaml`. Tests |

## Fuentes

- Jegadeesh y Titman (1993), *Returns to Buying Winners and Selling Losers*, Journal of Finance:
  https://econpapers.repec.org/RePEc:bla:jfinan:v:48:y:1993:i:1:p:65-91 · resumen con la cifra 6/6 ≈ 1 % al mes:
  https://www.anderson-review.ucla.edu/momentum/
- Jegadeesh y Titman (2001), *Profitability of Momentum Strategies* (NBER w7159):
  https://www.nber.org/system/files/working_papers/w7159/w7159.pdf
- Moskowitz, Ooi y Pedersen (2012), *Time Series Momentum*, Journal of Financial Economics:
  https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2089463 · https://econpapers.repec.org/RePEc:eee:jfinec:v:104:y:2012:i:2:p:228-250
- Hurst, Ooi y Pedersen (2017), *A Century of Evidence on Trend-Following Investing*:
  https://www.aqr.com/insights/research/journal-article/a-century-of-evidence-on-trend-following-investing ·
  resumen (67 mercados, 1880–2016, señales de 1/3/12 meses):
  https://alphaarchitect.com/2018/02/time-series-momentum-aka-trend-following-the-historical-evidence/
- Brock, Lakonishok y LeBaron (1992), *Simple Technical Trading Rules*, Journal of Finance:
  https://econpapers.repec.org/RePEc:bla:jfinan:v:47:y:1992:i:5:p:1731-64 · reglas (1-50, 1-150, 5-150, 1-200,
  2-200, banda 1 %, rupturas 50/150/200) según su réplica: https://documentos.fedea.net/documento/dt-1999-05/texto
- Sullivan, Timmermann y White (1999), *Data-Snooping, Technical Trading Rule Performance, and the Bootstrap*:
  https://www.fmg.ac.uk/sites/default/files/2020-11/dp303.pdf ·
  https://econpapers.repec.org/RePEc:bla:jfinan:v:54:y:1999:i:5:p:1647-1691
- Asness, Moskowitz y Pedersen (2013), *Value and Momentum Everywhere*, Journal of Finance:
  https://w4.stern.nyu.edu/facdir/lpederse/papers/ValMomEverywhere.pdf
- Novy-Marx (2012), *Is Momentum Really Momentum?*, Journal of Financial Economics:
  https://econpapers.repec.org/RePEc:eee:jfinec:v:103:y:2012:i:3:p:429-453
- Novy-Marx y Velikov (2016), *A Taxonomy of Anomalies and Their Trading Costs*, Review of Financial Studies:
  https://www.nber.org/papers/w20721 · cifras de la tabla 3 y 8: https://www.nber.org/papers/w20721.pdf
- Lesmond, Schill y Zhou (2004), *The Illusory Nature of Momentum Profits*: https://doi.org/10.1016/S0304-405X(03)00206-X
- Daniel y Moskowitz (2016), *Momentum Crashes*: https://www.nber.org/papers/w20439
- McLean y Pontiff (2016), *Does Academic Research Destroy Stock Return Predictability?*:
  http://doi.org/10.1111/jofi.12365 · resumen CFA:
  https://rpc.cfainstitute.org/research/cfa-digest/2016/06/does-academic-research-destroy-stock-return-predictability-digest-summary
- Chordia, Subrahmanyam y Tong (2014), *Have Capital Market Anomalies Attenuated…?*:
  https://ink.library.smu.edu.sg/lkcsb_research/4735
- De Groot, Huij y Zhou (2012), *Another Look at Trading Costs and Short-Term Reversal Profits*:
  https://repub.eur.nl/pub/25718 · resumen (rentable neta solo en las mayores):
  https://www.cxoadvisory.com/technical-trading/short-term-reversal-and-trading-friction/
- Zakamulin (2014), *The Real-Life Performance of Market Timing with Moving Average and Time-Series Momentum
  Rules*: https://link.springer.com/article/10.1057/jam.2014.25
- Faber (2007), *A Quantitative Approach to Tactical Asset Allocation*:
  https://papers.ssrn.com/sol3/papers.cfm?abstract_id=962461
- Detzel, Liu, Strauss, Zhou y Zhu (2021), *Learning and Predictability via Technical Analysis: Evidence from
  Bitcoin…*: https://econpapers.repec.org/RePEc:bla:finmgt:v:50:y:2021:i:1:p:107-137
- Liu, Tsyvinski y Wu (2022), *Common Risk Factors in Cryptocurrency*:
  https://econpapers.repec.org/RePEc:bla:jfinan:v:77:y:2022:i:2:p:1133-1177 · cifras de 1–4 semanas:
  https://cowles.yale.edu/sites/default/files/2022-10/LiuTsyvinskiWu2019%20COMMON%20RISK%20FACTORS.pdf
- Wong, Manzur y Chew (2003), *How Rewarding Is Technical Analysis? Evidence from Singapore*:
  https://ideas.repec.org/a/taf/apfiec/v13y2003i7p543-551.html
- Lento, Gradojevic y Wright (2007), *Investment Information Content in Bollinger Bands?*:
  https://doi.org/10.1080/17446540701206576
- RSI de Wilder (14 periodos, 70/30): https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/relative-strength-index-rsi
- Reglas de Bollinger: https://www.bollingerbands.com/bollinger-band-rules · 1,9σ con 10 y 2,1σ con 50:
  https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/bollinger-bands ·
  menos de 10 periodos no funciona bien:
  https://download.esignal.com/products/da/help/charts/chart_studies/available_chart_studies/boll.htm
- RSI(2) de Connors (filtro de media de 200, salida por media de 5):
  https://chartschool.stockcharts.com/table-of-contents/trading-strategies-and-models/trading-strategies/rsi-2
- Eficiencia de Kaufman: https://ta-lib.org/functions/er.html · KAMA(10,2,30):
  https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/kaufmans-adaptive-moving-average-kama
- Reglas de las Tortugas (20/55 días; fuente de practicantes):
  https://www.stockopedia.com/content/turtle-trading-rules-trend-following-investing-based-on-20-55-day-highs-58024
- Costes: investigación I1, `docs/investigacion/I1_costes_ibkr.md` en la rama `docs/investigacion-I1`.
- Simulación propia de rotación: script del anexo.

## Anexo — script de la simulación (§2)

Reproducible con `python -I sim.py` (solo necesita numpy). No forma parte del motor.

<details>
<summary>sim.py</summary>

```python
"""I3: rotación de las 3 estrategias sobre paseos aleatorios (sin ventaja: solo mide cuánto operan). numpy, semilla fija."""

import numpy as np

rng = np.random.default_rng(7)
N = 2000  # velas por serie (~8 años de bolsa)
YEARS = N / 252


def walk(sigma, k):
    return 100 * np.exp(np.cumsum(rng.normal(0, sigma, size=(k, N)), axis=1))


def sma(x, w):
    c = np.cumsum(np.insert(x, 0, 0.0))
    out = np.full(len(x), np.nan)
    out[w - 1 :] = (c[w:] - c[:-w]) / w
    return out


def zscore(x, w):  # Bollinger con desviación poblacional, como strategies/indicators.py
    m, m2 = sma(x, w), sma(x * x, w)
    return (x - m) / np.sqrt(np.maximum(m2 - m * m, 1e-12))


def rsi(x, p):  # Wilder, como strategies/indicators.py
    d = np.diff(x)
    g, l = np.maximum(d, 0), np.maximum(-d, 0)
    out = np.full(len(x), np.nan)
    ag, al = g[:p].mean(), l[:p].mean()
    for i in range(p, len(d) + 1):
        if i > p:
            ag, al = (ag * (p - 1) + g[i - 1]) / p, (al * (p - 1) + l[i - 1]) / p
        out[i] = 100 - 100 / (1 + ag / al) if al > 0 else 100
    return out


def er(x, w):  # eficiencia de Kaufman
    c = np.cumsum(np.insert(np.abs(np.diff(x)), 0, 0))
    out = np.full(len(x), np.nan)
    out[w:] = np.abs(x[w:] - x[:-w]) / (c[w:] - c[:-w])
    return out


def entries(state, side):  # nº de veces que se entra en `side` viniendo de otro estado
    return np.sum((state[1:] == side) & (state[:-1] != side))


print("1) Eficiencia de Kaufman en paseo aleatorio")
X = walk(0.01, 60)
for w in (10, 20, 50, 100):
    v = np.concatenate([er(x, w)[w:] for x in X])
    print(
        f"  ventana {w:3d}: mediana {np.median(v):.2f} p90 {np.quantile(v, 0.9):.2f} p99 {np.quantile(v, 0.99):.2f} "
        f"P(ER>=0.5) {np.mean(v >= 0.5):.1%} P(ER>=0.3) {np.mean(v >= 0.3):.1%}"
    )

print("2) Tendencia: entradas LONG por año y activo (min_gap 0.002)")
for sigma in (0.01, 0.03):
    X = walk(sigma, 60)
    for fast, slow in ((5, 20), (10, 50), (20, 50), (20, 100), (50, 200)):
        n = []
        for x in X:
            gap = ((sma(x, fast) - sma(x, slow)) / sma(x, slow))[slow:]
            n.append(entries(np.where(gap > 0.002, 1, np.where(gap < -0.002, -1, 0)), 1) / YEARS)
        print(f"  sigma {sigma:.0%}/vela MA{fast}/{slow}: {np.mean(n):.1f}")

print("3) Reversión: entradas (LONG o SHORT) por año y activo, sigma 1%/vela")
X = walk(0.01, 40)
for rp, lo, hi, bw, bs, tw, me in [
    (14, 30, 70, 20, 2.0, 50, 0.5),
    (14, 30, 70, 20, 2.0, 50, 1.0),
    (14, 30, 70, 20, 1.6, 50, 0.5),
    (14, 30, 70, 20, 2.4, 50, 0.5),
    (14, 25, 75, 20, 2.0, 50, 0.5),
    (14, 35, 65, 20, 2.0, 50, 0.5),
    (14, 30, 70, 20, 2.0, 50, 0.3),
    (5, 20, 80, 20, 2.0, 50, 0.5),
    (2, 10, 90, 20, 2.0, 50, 0.5),
]:
    n = []
    for x in X:
        r, z, e = rsi(x, rp), zscore(x, bw), er(x, tw)
        s = np.where((r <= lo) & (z <= -bs) & (e < me), 1, np.where((r >= hi) & (z >= bs) & (e < me), -1, 0))[60:]
        n.append((entries(s, 1) + entries(s, -1)) / YEARS)
    print(f"  RSI{rp} {lo}/{hi} BB{bw} {bs}σ ER{tw}<{me}: {np.mean(n):.1f}")

print("4) Momentum: entradas en el 30 % mejor por año y activo, universo de 20 paseos (sigma 1,5%/vela)")
U = walk(0.015, 20)
for lb, sk in ((21, 0), (63, 21), (126, 21), (252, 21)):
    ret = U[:, lb : N - sk] / U[:, : N - sk - lb]
    top = ret.argsort(0).argsort(0) / (len(U) - 1) >= 0.7
    daily = np.sum(top[:, 1:] & ~top[:, :-1]) / len(U) / (ret.shape[1] / 252)
    m = top[:, ::21]
    monthly = np.sum(m[:, 1:] & ~m[:, :-1]) / len(U) / (m.shape[1] / 12)
    print(f"  lookback {lb:3d} skip {sk:2d}: {daily:.1f} revisando cada vela; {monthly:.1f} revisando cada 21 velas")
```

</details>
