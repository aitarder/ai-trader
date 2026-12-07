# I5 · Noticias, sentimiento y miedo del mercado

> Investigación de Carlos (bloque I5). Fecha de consulta de precios y condiciones: 5 de diciembre de 2026.
> Los precios cambian: antes de pagar nada, mirad la página oficial enlazada en "Fuentes".
> Regla del proyecto que manda en todo este documento: **las noticias y el miedo solo sirven para BAJAR el riesgo**
> (reducir tamaño o bloquear entradas), nunca para abrir operaciones ni para competir en velocidad.

## Resumen en 6 líneas

1. Para empezar no hace falta pagar nada: calendario de resultados (Finnhub gratis), put/call (Cboe), miedo cripto
   (alternative.me), GDELT y las noticias gratuitas de IBKR cubren lo necesario para las reglas de riesgo.
2. Lo más valioso que podemos hacer ya es **grabar nosotros las noticias en vivo** con la hora en que nos llegaron:
   ningún proveedor barato dice de forma fiable *cuándo se conoció* cada noticia en el pasado (Tiingo es la excepción).
3. Cuando toque el módulo de noticias: **Tiingo Power (30 $/mes)** por su campo `crawlDate`, o Massive Starter (29 $/mes)
   si I2 elige Massive para precios. Claude Haiku para clasificar cuesta **menos de 5 $/mes**.
4. Claude ya "conoce" el pasado hasta su fecha de corte, así que **una clasificación de noticias anteriores a esa fecha
   no vale para el backtest**. El módulo de noticias arranca en modo sombra y se valida solo con datos posteriores.
5. La evidencia académica apoya **reducir riesgo cuando sube el miedo/volatilidad** (mejora el riesgo, no garantiza
   más beneficio) y apoya que el sentimiento de prensa predice **volatilidad y movimientos que luego se revierten**, no
   una dirección fiable. Por eso: solo ajuste de riesgo.
6. Coste total propuesto: **0 $/mes** ahora; **≈ 35 $/mes** (30 $ Tiingo + < 5 $ Haiku) cuando se active el módulo de noticias.

## 1. Qué necesita el motor (recordatorio del contrato)

- `events/` entrega `MarketEvent` (`core/contracts.py`): `event_id`, `detected_at` (UTC), `category`, `instruments`
  (vacío = todo el mercado), `impact`, `urgency`, `confidence` (0..1), `expected_direction` y `summary`.
- `EventSource.events(as_of)` solo puede devolver eventos con `detected_at <= as_of`: `engine/runner.py` lanza
  `LookAheadError` si no. Por eso, para cada fuente, lo decisivo es **qué fecha usamos como `detected_at`**.
- El motor pasa al director (`portfolio/`) los eventos del activo y los de todo el mercado. Hoy el director v1 los
  ignora (paso 10 de S2) y `risk/` no los recibe. C5 (`events/fear.py`, VIX, PR #17, aún sin fusionar en `main`) produce eventos `miedo`
  con `expected_direction = FLAT`, que es justo el uso que propone este documento.
- Las órdenes se ejecutan en la vela siguiente y trabajamos en horas–días–semanas. Un retraso de minutos u horas en
  la noticia **no importa**; lo que sí importa es no fecharla antes de tiempo en el backtest.

## 2. La regla de oro del point-in-time para noticias

Cada noticia tiene varias fechas y no son lo mismo:

| Fecha | Qué es | ¿Sirve como `detected_at`? |
| --- | --- | --- |
| Publicación (`published`) | La que pone el medio | Solo con un margen de seguridad: el proveedor pudo recibirla horas después |
| Llegada al proveedor (`crawlDate` en Tiingo) | Cuándo la tuvo el proveedor | Sí: es lo más cercano a "cuándo se pudo saber" |
| Llegada a nosotros (`received_at`) | Cuándo la descargó nuestro motor | Sí, la más segura (solo existe desde que grabemos) |
| Clasificación (`classified_at`) | Cuándo Claude la clasificó | Hay que respetarla también: el evento no existe antes |

**Regla propuesta:** `detected_at = max(fecha de llegada conocida, classified_at)`. Si la fuente solo da la fecha de
publicación, `detected_at = published + margen` (propuesta: 2 horas, PROVISIONAL), y además nunca se reclasifica
el pasado (ver sección 5).

Avisos de los propios proveedores que justifican esto:

- Massive (antes Polygon) dice que su `published_utc` es la hora del medio, que los artículos pueden llegar
  varias horas después y que su API no puede mostrar qué había disponible en una fecha pasada: recomiendan
  guardar uno mismo la hora de recepción.
- Tiingo guarda `crawlDate` (cuándo entró en su base, sin intervención del medio). Si hay mucha distancia entre
  `crawlDate` y `publishedDate`, la noticia se **rellenó después** (backfill) y no se conocía en tiempo real.
  Regla: en backtest, una noticia de Tiingo cuenta desde su `crawlDate`, nunca desde `publishedDate`.

## 3. Comparativa de fuentes de noticias

Leyenda de "PIT" (point-in-time): **Bueno** = la fuente da la hora en que la tuvo; **Parcial** = solo hora de
publicación, hay que añadir margen; **No** = no hay forma de saberlo.

| Fuente | Qué da | Cobertura | Latencia | Histórico | PIT | Límites / licencia | Coste al mes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Alpha Vantage NEWS_SENTIMENT** | Titular, resumen, temas, puntuación de sentimiento por artículo y por ticker | Acciones, cripto, forex, temas | No documentada | No documentan desde cuándo (los ejemplos usan 2022) | Parcial | El endpoint aparece marcado **Premium**; con la clave gratuita del conector nos respondió "premium endpoint" | 49,99 $ (75 pet./min) a 249,99 $ (1.200 pet./min) |
| **Finnhub** | Noticias por empresa; sentimiento de noticias y social (Reddit/Twitter) es premium | EE. UU. en gratis; global en planes caros | Tiempo real | Gratis: 1 año. Fundamental-1: 3 años. Fundamental-2: 20 años | Parcial | 60 llamadas/min gratis, uso personal | 0 $; 50 $/mercado (3 años); 200 $/mercado (20 años) |
| **Massive (Polygon) – noticias propias** | Noticias por ticker; desde 2-jul-2024 campo `insights` con sentimiento y una frase de motivo | Acciones EE. UU. | Actualización horaria; puede llegar horas tarde | Desde 2016, pero casi vacío antes de abril de 2021; plan Basic 2 años | Parcial (lo reconocen ellos) | Uso individual | Incluido en Stocks Starter, 29 $ |
| **Massive + Benzinga** | Noticias Benzinga completas con tickers, canales y etiquetas de sentimiento | Acciones EE. UU. | Tiempo real (API v2) | Registros desde 27-abr-2009 según Massive | Parcial | Uso individual | Desde 99 $ además del plan |
| **Benzinga directo** | Noticias, calendarios, ratings | Acciones EE. UU. | Tiempo real | Amplio | Parcial | Precio no público para API (empresa) | Desconocido (hay un nivel gratuito "Basic" en AWS Marketplace con un subconjunto) |
| **NewsAPI.org** | Noticias generales (no financieras) | Global, muchos medios | Tiempo real en Business | Business: 5 años. Gratis: 1 mes y 24 h de retraso | Parcial | El plan gratis **prohíbe** producción, incluso uso interno | 0 $ (solo desarrollo); 449 $; 1.749 $ |
| **GDELT** | Noticias mundiales codificadas: eventos, temas, tono, menciones con hora de publicación | Mundial, 65+ idiomas | Cada 15 min | Eventos y GKG 2.1 desde feb-2015 (BigQuery/ficheros); API DOC con ventana limitada (3 meses por defecto) | Bueno para la serie de 15 min (los ficheros se publican por intervalos) | Gratis; ritmo ~1 petición cada 5 s en la API | 0 $ |
| **Tiingo News** | Noticias de 1.000+ medios, etiquetas y tickers | Acciones, ETF, FX, cripto | Tiempo real | Power: **3 meses consultables** + todo lo nuevo; más (hasta 15 años) solo hablando con ventas | **Bueno** (`crawlDate`) | Power: uso personal interno, 10.000 pet./hora | 0 $ (Starter, muy limitado); **30 $** (Power); 50 $ (Business, uso comercial interno) |
| **EODHD** | Noticias con texto completo y sentimiento (`polarity`, pos/neg/neu); sentimiento diario agregado | Acciones, ETF, forex, cripto | Su página de producto habla de 15–60 min de retraso | Gratis: último año; pagados: "historia completa" (sin fecha de inicio publicada) | Parcial | Cada petición de noticias gasta 5 llamadas (+5 por ticker) | Desde 19,99 $; All-in-One 99,99 $ |
| **IBKR (API de TWS)** | Titulares en vivo y titulares históricos (`reqHistoricalNews`, máx. 300 por petición) | Según proveedor | Tiempo real | No documentan la profundidad | Parcial | Hay que activar cada proveedor en TWS/Gateway | **Gratis:** Briefing.com (BRFG, BRFUPDN) y Dow Jones Newsletters (DJNL). **Benzinga (BZ): 35 $** |

Notas:

- **Alpaca** también ofrece noticias (de Benzinga) por API; su documentación no deja claro qué plan las incluye ni la
  profundidad. Como no es nuestro broker, no lo recomiendo.
- El sentimiento "de serie" de los proveedores (Alpha Vantage, EODHD, Massive `insights`) es una caja negra: no
  sabemos con qué modelo ni **cuándo** se calculó. El de Massive se calcula desde julio de 2024 con lo que parece un
  modelo de lenguaje, así que tiene el mismo problema de "memoria" que Claude (sección 5). Prefiero clasificar
  nosotros con Haiku y guardar la fecha.

## 4. Indicadores de miedo y calendario de resultados

| Fuente | Qué da | Histórico | PIT | Licencia | Coste |
| --- | --- | --- | --- | --- | --- |
| **VIX** (ya en C5) | Volatilidad implícita del S&P 500 | Décadas (Yahoo vía `data/`) | Bueno: cierre a las 16:15 NY | — | 0 $ |
| **Cboe put/call** (total, índices, acciones, ETP, VIX, SPX) | Ratio diario de volumen de puts / calls | CSV gratis de nov-2006 a oct-2019; después, una página de estadísticas por día | Bueno: dato del día, publicado tras el cierre | Sujeto a las condiciones de la web de Cboe (revisar antes de automatizar la descarga) | 0 $ (DataShop para datos a medida, de pago) |
| **Alpha Vantage HISTORICAL_PUT_CALL_RATIO** | Put/call por acción o ETF (cadena entera y por vencimiento) | Desde 2008-01-01 | Bueno (cierre de sesión) | Premium | Dentro de 49,99 $+ |
| **Índice Fear & Greed de CNN** (acciones) | Índice 0–100 de 7 componentes | Solo vía endpoint **no oficial** o recopilaciones de terceros (2011–hoy) | Dudoso: el valor del día cambia durante la sesión | Sin API ni licencia oficiales | 0 $, pero **no recomendado** |
| **Fear & Greed cripto (alternative.me)** | Índice diario 0–100 | `limit=0` devuelve todo el histórico (desde 2018 según terceros; la página no lo dice) | Bueno: un valor al día con `timestamp` | Uso comercial permitido **con atribución visible** junto al dato | 0 $ |
| **AAII Sentiment Survey** | % alcistas/bajistas de inversores particulares, semanal | Desde julio de 1987 | Bueno: votación jueves–miércoles, publicado el jueves por la mañana | Hoja histórica para socios; uso individual | Cuota de socio AAII (los planes con herramientas de sentimiento cuestan cientos de $/año) |
| **Calendario de resultados – Finnhub** | Fechas de presentación, EPS estimado | Gratis: 1 mes + tiempo real (EE. UU.); All-in-One: 20 años | Parcial (ver abajo) | Uso personal | 0 $ |
| **Calendario de resultados – Alpha Vantage** | Próximos resultados a 3, 6 o 12 meses | Solo futuro | Bueno en vivo | — | Gratis con límite diario |
| **Sentimiento social** (Finnhub Reddit/Twitter, otros) | Menciones y tono | Variable | Parcial | Premium en Finnhub | De pago; **no recomendado** en esta fase |

**Problema del calendario de resultados en el backtest:** los históricos dan la fecha *real* de presentación, pero no
**cuándo se anunció esa fecha**. Si suponemos que se sabía desde siempre, el backtest esquiva sustos que en real no
habríamos esquivado (sesgo optimista). No he encontrado un dato fiable de con cuánta antelación se confirman las
fechas. Propuesta PROVISIONAL: en backtest, tratar la fecha como conocida solo **5 sesiones antes**; en vivo, desde
que aparece en el calendario descargado (guardando `received_at`).

## 5. Clasificar noticias con Claude Haiku

### Qué hace la clasificación

Por cada noticia (titular + resumen, no hace falta el texto completo) Haiku devuelve un JSON fijo, sin texto libre:

```json
{"tickers": ["AAPL"], "category": "regulatorio", "severity": 0.8, "direction": "negativa",
 "is_scheduled": false, "novelty": "nueva", "confidence": 0.7}
```

- `category` de una lista cerrada: `resultados`, `guia_beneficios`, `regulatorio`, `fraude_contabilidad`, `litigio`,
  `fusion_adquisicion`, `suspension_cotizacion`, `macro`, `geopolitica`, `cripto_hack_o_exchange`, `otro`.
- `severity` 0..1 = cuánto puede mover el precio (pasa a `impact`). `direction` solo se guarda para el diario y
  para explicar; **no** se usa para abrir operaciones (en el `MarketEvent` va `FLAT`, como hace C5).

### Coste estimado por 1.000 noticias

Precios oficiales de Anthropic (consultados hoy): **Haiku 5.5** = 0,10 $ por millón de tokens de entrada y 0,50 $ por
millón de salida (para prompts de hasta 100.000 tokens); **Haiku 4.5** = 1 $ y 5 $. La **Batch API** descuenta un 50 %
y las lecturas de caché de prompt cuestan 0,1× la entrada.

Supuestos (míos, a medir en real): instrucciones fijas de ~400 tokens (por debajo del mínimo cacheable de 512 tokens
de Haiku 5.5 y de 4.096 de Haiku 4.5: **no se cachean**), noticia de ~250 tokens, respuesta de ~60 tokens con
`effort: low` (Haiku 5.5 piensa por defecto y esos tokens se cobran como salida; su tokenizador cuenta ~1–1,35× más
tokens que el de 4.5).

| Modelo | Normal | Con Batch API |
| --- | --- | --- |
| Haiku 5.5 | ≈ 0,10–0,15 $ por 1.000 noticias | ≈ 0,05–0,08 $ |
| Haiku 4.5 | ≈ 0,95 $ por 1.000 noticias | ≈ 0,48 $ |

Volumen realista: 50 activos × ~10 noticias/día ≈ 15.000 noticias/mes → **≈ 1,5–2,5 $/mes con Haiku 5.5** (unos 14 $/mes con
Haiku 4.5). Aunque se mande el texto completo (~1.500 tokens) seguimos por debajo de 5 $/mes. Encaja con los 15–25 $/mes
de API que ya prevé `docs/ARQUITECTURA.md`.

### Cómo hacerlo reproducible (imprescindible para el backtest)

1. **Clasificar una sola vez y guardar.** Tabla `news_classifications` (Parquet/DuckDB) con: `news_id`, `received_at`,
   `classified_at`, `model_id` exacto (p. ej. `claude-haiku-5-5`), `prompt_version` (hash del prompt), la entrada
   enviada y el JSON devuelto. El backtest **lee esa tabla**; nunca llama a Claude.
2. **No reclasificar el pasado.** Si cambiamos el prompt o el modelo, la versión nueva solo se aplica a noticias que
   lleguen después; la antigua se queda como estaba. Si se quiere comparar, se guarda en paralelo con otra
   `prompt_version` y solo se usa en backtest desde la fecha en que empezó a funcionar.
3. **`detected_at = max(received_at, classified_at)`**. Una noticia clasificada con 3 horas de retraso no existe
   para el motor hasta 3 horas después.
4. **Mismo resultado ante la misma entrada:** salida JSON validada con esquema (structured outputs) y `effort: low`; sin
   `temperature` (Haiku 5.5 rechaza con error 400 cualquier valor de muestreo distinto del de por defecto); si no valida,
   la noticia queda "sin clasificar" (neutral), no se reintenta con otro texto. Aun así un modelo por API no garantiza
   respuestas idénticas siempre: por eso lo que manda es lo guardado, no volver a llamar.
5. **Si Claude falla o no hay saldo:** el módulo devuelve `[]` (neutral) y el motor sigue con el resto, como pide
   ARQUITECTURA.

### Por qué la IA no debe "recordar" el pasado

Claude se entrenó con textos hasta su fecha de corte (Haiku 5.5: conocimiento fiable hasta junio de 2026). Si le damos
una noticia de 2022, puede "saber" qué pasó después con esa empresa y clasificarla mejor de lo que habría podido en su
momento. El backtest saldría bonito y falso. La literatura lo confirma:

- **Glasserman y Lin (2023)** separan dos efectos: el *look-ahead* (el modelo conoce lo que pasó después) y la
  *distracción* (lo que sabe de la empresa contamina la lectura del titular). Proponen anonimizar el nombre de la
  empresa; encontraron que la distracción pesaba más, sobre todo en empresas grandes.
- **Sarkar y Vafa (2024; ICML 2025)** dan tests directos y encuentran sesgo de anticipación en dos aplicaciones de predicción;
  su remedio es usar modelos entrenados solo con texto anterior al periodo analizado.
- **He, Lv, Manela y Wu (2025)** entrenan modelos "cronológicamente consistentes" (ChronoBERT/ChronoGPT) y estiman
  que en su aplicación de noticias el sesgo es **modesto**, pero dependiente del modelo y la tarea.

Conclusión práctica para nosotros:

- La clasificación de Haiku **solo cuenta como prueba fuera de muestra para noticias posteriores a su fecha de corte**
  (julio de 2026 en adelante con Haiku 5.5). Antes de eso, cualquier backtest con Haiku es solo orientativo.
- Al cambiar de modelo, la fecha de corte avanza: lo que se valida es la combinación (modelo, prompt) desde que operó.
- Anonimizar el ticker y el nombre de la empresa en el prompt (sustituir por "EMPRESA_A") reduce la distracción y es
  barato. Propuesta: hacerlo siempre.
- Las reglas que sí se pueden probar con historia larga (VIX, put/call, calendario de resultados, miedo cripto) son
  mecánicas y no usan IA: esas se validan ya con walk-forward.

## 6. Evidencia: ¿el sentimiento o el miedo ayudan a reducir drawdown?

| Estudio | Qué encontró | Qué nos dice |
| --- | --- | --- |
| **Moreira y Muir (2017), Journal of Finance** | Carteras que reducen exposición cuando la volatilidad reciente es alta obtienen más Sharpe; toman mucho menos riesgo en recesiones y crisis (1929, 1987, 2008) | Apoya bajar tamaño cuando hay miedo (lo que hace C5 con el VIX) |
| **Cederburg, O'Doherty, Wang y Yan (2020), JFE**; **Liu et al. (2019)** | Fuera de muestra y aplicable en tiempo real, la ventaja de la gestión por volatilidad es **mixta**; el estudio original calibraba con toda la muestra (sesgo de mirar al futuro) | No esperar milagros: reducir riesgo, no apalancar; validar en nuestro walk-forward |
| **Tetlock (2007), Journal of Finance** | El pesimismo de una columna del WSJ predice presión bajista **seguida de vuelta a los fundamentales**; el pesimismo extremo (alto o bajo) predice más volumen | El sentimiento de prensa anuncia agitación temporal, no una dirección estable → usar para riesgo |
| **García (2013), Journal of Finance** | El efecto del contenido de las noticias sobre los rendimientos se concentra en recesiones | El sentimiento pesa más cuando ya hay miedo: combinar con VIX |
| **Da, Engelberg y Gao (2015), Review of Financial Studies** (índice FEARS de búsquedas en Google) | Predice reversiones a corto plazo, **subidas temporales de volatilidad** y salidas de dinero de fondos de acciones | Otra vez: el miedo anuncia volatilidad; útil para recortar tamaño |
| **Shao, Stoumbos y Zhang (2021), Review of Accounting Studies** | Desde 2003 los ~4 días de presentación de resultados explican **~20 % del rendimiento anual** de una acción | Los días de resultados concentran el riesgo de salto (gaps que saltan stops) → bloquear entradas justo antes |
| **Lopez-Lira y Tang (2023)** | Las puntuaciones de ChatGPT sobre titulares predicen rendimientos del día siguiente | Hay información en las noticias, pero es un efecto rápido de 1 día: los grandes llegan antes. Coherente con no competir en velocidad |
| **Put/call agregado de Cboe** | No he encontrado un estudio sólido y reciente que muestre que el ratio agregado reduzca drawdown por sí solo | Usarlo solo como confirmación secundaria y con peso bajo |

**Balance honesto:** hay buena base para *recortar riesgo cuando sube el miedo o antes de eventos con salto
conocido* (mejora drawdown y volatilidad, no necesariamente el beneficio). La base para usar el *tono* de las
noticias es más débil y de horizonte muy corto. Por eso la condición de paso de la Fase 3 (mejorar el drawdown fuera
de muestra sin empeorar el neto) hay que demostrarla en nuestro walk-forward, regla a regla.

## 7. Cómo usarlo solo para ajustar riesgo (diseño)

Principio: cada evento produce un **multiplicador de riesgo entre 0 y 1** para entradas nuevas (0 = bloquear).
Nunca sube por encima de 1, nunca abre ni cierra posiciones por sí mismo, y cerrar (`FLAT`) siempre se permite.
Se toma el **mínimo** de los multiplicadores activos (no se multiplican entre sí para no castigar dos veces el mismo
miedo, porque VIX, put/call y noticias negativas están muy correlacionados).

Reglas propuestas (todas PROVISIONALES, a fijar por walk-forward y por Carlos y Sebastián):

| Regla | Fuente | Afecta a | Multiplicador |
| --- | --- | --- | --- |
| R1 Miedo de mercado | VIX (C5) | Acciones, ETF, índices | `1 − 0,5 × impact` (VIX 22 → 1; VIX 40 → 0,5) |
| R2 Put/call alto | Cboe total o de acciones, media de 5 días por encima de su percentil 90 de 1 año | Acciones, ETF, índices | 0,75 |
| R3 Resultados próximos | Calendario | Solo esa acción | 0 desde 2 sesiones antes hasta la sesión siguiente a la presentación |
| R4 Noticia grave de empresa | Haiku: `severity ≥ 0,7` y categoría en {regulatorio, fraude_contabilidad, litigio, suspension_cotizacion, fusion_adquisicion} | Solo ese activo | 0 durante 3 sesiones |
| R5 Miedo cripto extremo | alternative.me ≤ 20 | Solo cripto | 0,5 |
| R6 Evento cripto grave | Haiku: `cripto_hack_o_exchange` con `severity ≥ 0,7` | Cripto | 0 durante 2 días |
| R7 Geopolítica/macro grave (opcional, más tarde) | GDELT + Haiku | Todo | 0,75 |

Detalles importantes:

- **Por clase de activo.** Hoy un evento con `instruments = ()` llega a todos los activos, también a cripto. El VIX no
  debería frenar Bitcoin con la misma fuerza (ni el miedo cripto a las acciones). El ajuste debe mirar la clase de
  activo o los eventos deben listar a quién afectan.
- **Posiciones abiertas:** estas reglas solo frenan entradas nuevas. Si además se quiere reducir posiciones abiertas
  antes de resultados es una decisión de producto (Carlos y Sebastián), no la tomo yo.
- **Todo al diario:** cada recorte guarda el `event_id` y el motivo ("bloqueado: resultados de AAPL en 2 sesiones").

## Propuesta concreta

**Qué contratar y cuándo:**

| Cuándo | Qué | Coste/mes |
| --- | --- | --- |
| Ya (Etapa 1–3, paper) | Finnhub gratis (calendario de resultados y noticias de 1 año para pruebas), Cboe put/call (CSV 2006–2019 + página diaria), alternative.me (con atribución en la app), GDELT, noticias gratis de IBKR (BRFG, BRFUPDN, DJNL) | **0 $** |
| Ya | **Empezar a grabar noticias en vivo** con `received_at` (IBKR gratis + Finnhub gratis): es nuestro histórico point-in-time de verdad | 0 $ |
| Al empezar el bloque de noticias (C15) | **Tiingo Power** (por `crawlDate`; si I2 elige Massive para precios, usar Massive Starter + sus noticias y añadir margen de 2 h) | **30 $** (o 29 $) |
| Mismo momento | Claude **Haiku 5.5** por API con Batch API y límite de gasto de 10 $/mes en la consola | **< 5 $** |
| Solo al pasar a dinero real, si hace falta velocidad | Benzinga vía IBKR | 35 $ |
| No contratar | NewsAPI (449 $, generalista), Alpha Vantage premium solo por noticias (sentimiento opaco, sin hora de llegada), CNN Fear & Greed (sin API oficial), sentimiento social de pago | — |

**Coste total:** 0 $/mes hasta activar noticias; después **≈ 35 $/mes** (30 $ Tiingo + < 5 $ Haiku), o ≈ 70 $/mes
si en real se añade Benzinga.

**Cambios en `config/events.example.yaml`** (secciones nuevas, todo PROVISIONAL):

```yaml
earnings_calendar_v1:
  block_sessions_before: 2      # R3: sin entradas desde 2 sesiones antes...
  block_sessions_after: 1       # ...hasta 1 sesión después de la presentación
  assume_known_sessions_before: 5  # backtest: la fecha se da por conocida solo 5 sesiones antes
put_call_v1:
  series: equity                # equity | total
  smoothing_days: 5
  high_percentile: 0.90
  percentile_window_days: 252
  risk_multiplier: 0.75
crypto_fear_v1:
  extreme_fear_level: 20
  risk_multiplier: 0.5
  attribution: "Fear & Greed Index: alternative.me"
news_v1:
  mode: shadow                  # shadow = se graba y se clasifica, pero no ajusta riesgo
  model_id: claude-haiku-5-5
  effort: low
  anonymize_entities: true
  publish_margin_hours: 2       # fuentes sin hora de llegada: published + 2 h
  severe_threshold: 0.7
  block_sessions: 3
  valid_from: "2026-07-01"      # solo cuenta como fuera de muestra tras la fecha de corte del modelo
event_overlay_v1:               # la usaría portfolio/ (bloque de Sebastián)
  vix_reduction_at_max: 0.5     # R1: 1 - 0,5 × impact
  combine: min                  # mínimo de multiplicadores, nunca > 1
```

## Bloques propuestos

IDs de `docs/TAREAS.md` (Etapa 2b).

| ID | Dueño | Rama | Qué entregar |
| --- | --- | --- | --- |
| C10 | Carlos | `feat/events-resultados` | `events/earnings.py`: `EarningsEventSource` (cumple `EventSource`) con calendario de Finnhub en vivo y fichero histórico de fechas; evento `resultados` por acción con `urgency` según sesiones que faltan; regla `assume_known_sessions_before` en backtest; `received_at` guardado en vivo. Tests: evento dentro de la ventana, nada fuera, nunca antes de conocerse la fecha |
| C14 | Carlos | `feat/events-sentimiento` | `events/put_call.py` (Cboe, percentil móvil sin mirar al futuro, dato del día disponible tras el cierre) y `events/crypto_fear.py` (alternative.me, solo `instruments` cripto). Categoría `miedo`, `expected_direction = FLAT`. Tests con series sintéticas y datos que faltan → neutral |
| C15 | Carlos | `feat/events-noticias` | `events/news_store.py` (grabación de noticias con `published_at`, `received_at`, proveedor, id), `events/news_classifier.py` (Haiku, prompt versionado y anonimizado, JSON validado, guarda `classified_at`/`model_id`/`prompt_version`, nunca reclasifica), `events/news.py` (`NewsEventSource` que lee SOLO lo guardado; `detected_at = max(llegada, clasificación)`). Modo `shadow` por defecto. Tests con cliente de Claude falso; sin clave → `[]` |
| S11 | Sebastián | `feat/portfolio-eventos` | `portfolio/event_overlay.py`: función determinista `(eventos, instrumento, clase de activo) → (multiplicador 0..1, motivos)` con las reglas R1–R6 y la sección `event_overlay_v1`; el director la aplica a `proposed_fraction` (0 → `None` con motivo) y nunca toca un `FLAT`. Sin IA ni azar. Tests de cada regla y de "nunca > 1". Alternativa si preferís que lo decida `risk/`: añadir `events` a `RiskGate.evaluate` (cambia `core/`, hay que acordarlo los dos) |

Orden sugerido: C10 → C14 → S11 (con C5 ya fusionado) → walk-forward con y sin overlay → C15 en modo sombra
→ activar R4/R6 solo tras ≥ 6 meses de noticias clasificadas posteriores a la fecha de corte del modelo.

## Fuentes

Proveedores y precios (consultados el 5-dic-2026):

- Alpha Vantage, documentación (NEWS_SENTIMENT y HISTORICAL_PUT_CALL_RATIO marcados Premium): https://www.alphavantage.co/documentation/
- Alpha Vantage, planes premium: https://www.alphavantage.co/premium/
- Finnhub, plan gratis (noticias 1 año, calendario de resultados 1 mes): https://finnhub.io/pricing
- Finnhub, planes Fundamental-1/2 (50 $ y 200 $ por mercado; noticias 3 y 20 años): https://www.finnhub.io/pricing-fundamental-data
- Finnhub, documentación de la API: https://www.finnhub.io/docs/api
- Massive, antigüedad de noticias y sentimiento (`published_utc`, `insights` desde 2-jul-2024): https://massive.com/knowledge-base/article/how-far-back-does-massives-news-and-sentiment-data-go
- Massive + Benzinga (desde 99 $/mes): https://massive.com/blog/benzingadata-partnership
- Massive, cambio de nombre y planes de acciones (Starter 29 $): https://apicostcalc.com/blog/polygon-massive-rebrand-api-pricing.html
- Benzinga, nivel gratuito "Basic" en AWS Marketplace: https://aws.amazon.com/marketplace/pp/prodview-xwgvhwowjmw3g
- NewsAPI, precios y uso del plan gratis: https://newsapi.org/pricing
- GDELT, ampliación de la ventana de la API DOC: https://blog.gdeltproject.org/doc-2-0-updates-1-5-year-searching-and-updated-mobile-interface/
- GDELT, fuentes y antigüedad (Events/GKG 2.1 desde feb-2015): https://rbozydar.github.io/py-gdelt/getting-started/data-sources
- Tiingo, precios (Power 30 $, noticias con 3 meses consultables): https://www.tiingo.com/about/pricing
- Tiingo, documentación de noticias (`publishedDate`, `crawlDate`): https://www.tiingo.com/documentation/news
- Tiingo News en QuantConnect (10.000 acciones desde enero de 2014): https://www.quantconnect.com/data/tiingo-news-feed
- EODHD, API de noticias (coste por petición, campos de sentimiento): https://eodhd.com/financial-apis/financial-news-api
- EODHD, paquete de calendario y noticias (retraso 15–60 min): https://eodhd.com/lp/calendar-and-news-api
- EODHD, precios: https://eodhd.com/pricing
- IBKR, proveedores de noticias por API (gratis y Benzinga 35 $): https://www.interactivebrokers.com/docs/market-data/popular-market-data-subscriptions/news-data
- IBKR, titulares históricos (`reqHistoricalNews`): https://www.interactivebrokers.com/docs/tws-api/doc/news/historical-headlines.md
- Alpaca, noticias históricas: https://docs.alpaca.markets/us/docs/historical-news-data.md
- Cboe, descarga histórica de put/call (2006–2019): https://www.cboe.com/us/options/market_statistics/historical_data/
- Cboe, estadísticas diarias: https://www.cboe.com/markets/us/options/market-statistics/daily/
- alternative.me, Fear & Greed cripto (API y condiciones de atribución): https://alternative.me/crypto/fear-and-greed-index/
- CNN Fear & Greed, endpoint no oficial usado por terceros: https://trendspider.com/trading-tools-store/indicators/69e799-cnn-fear-greed-index/
- CNN Fear & Greed, histórico recopilado por terceros: https://www.finhacker.cz/en/fear-and-greed-index-historical-data-and-chart/
- AAII Sentiment Survey (desde 1987, publicado los jueves): https://www.aaii.com/sentiment-survey
- Anthropic, precios de la API (Haiku 5.5, Haiku 4.5, Batch, caché): https://platform.claude.com/docs/en/about-claude/pricing
- Anthropic, modelos y fecha de corte de conocimiento: https://platform.claude.com/docs/en/models/overview

Estudios:

- Moreira y Muir (2017), "Volatility-Managed Portfolios", Journal of Finance: https://www.nber.org/papers/w22208
- Cederburg, O'Doherty, Wang y Yan (2020), "On the performance of volatility-managed portfolios", JFE: https://www.lehigh.edu/~xuy219/research/COWY.pdf
- Crítica de sesgo de anticipación en Moreira–Muir (Liu et al., resumen): https://www.proquest.com/docview/2310945816
- Tetlock (2007), "Giving Content to Investor Sentiment", Journal of Finance: https://www.columbia.edu/~pt2238/papers/Tetlock_Media_Sentiment_JF.pdf
- García (2013), "Sentiment during Recessions", Journal of Finance: https://leeds-faculty.colorado.edu/garcia/media_v33.pdf
- Da, Engelberg y Gao (2015), "The Sum of All FEARS", Review of Financial Studies: https://www3.nd.edu/~pgao/papers/FEARS_20131007.pdf
- Shao, Stoumbos y Zhang (2021), resultados y ~20 % del rendimiento anual, Review of Accounting Studies: https://link.springer.com/10.1007/s11142-020-09572-7
- Lopez-Lira y Tang (2023), "Can ChatGPT Forecast Stock Price Movements?": https://arxiv.org/abs/2304.07619
- Glasserman y Lin (2023), sesgo de anticipación en sentimiento con GPT: https://arxiv.org/abs/2309.17322
- Sarkar y Vafa (2024; ICML 2025), "Lookahead Bias in Pretrained Language Models": https://icml.cc/virtual/2025/48685
- He, Lv, Manela y Wu (2025), "Chronologically Consistent Large Language Models": https://arxiv.org/abs/2502.21206
