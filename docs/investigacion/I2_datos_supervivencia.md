# I2 · Datos sin sesgo de supervivencia

> Investigación de Carlos (bloque I2 de `docs/TAREAS.md`). Fecha: 5 de diciembre de 2026.
> Precios en dólares, tal como los publica cada proveedor (el cobro en euros depende del cambio del día).
> Cada dato lleva su número de fuente; la lista completa está al final. Si algo no se encontró, se dice.

## Resumen en 5 líneas

1. Hoy usamos Yahoo, que **no tiene empresas deslistadas**: cualquier backtest sobre acciones individuales sale inflado.
2. El sesgo no es pequeño: en un momentum sobre el S&P 100 la rentabilidad anual pasa de **26 % a 12,2 %** al
   incluir las deslistadas [P1].
3. La opción con mejor relación precio/cobertura para nosotros es **Sharadar "Prices"** (acciones y ETF de EE. UU.
   desde 1998, con deslistadas, acciones corporativas y miembros históricos del S&P 500): **299 $/año** [S1][S2].
4. Ningún proveedor barato da la **fecha de anuncio** de los splits; para dividendos sí la dan EODHD, Massive y
   Tiingo. Para nuestro backtest no es imprescindible (ver "Fecha de anuncio" abajo).
5. Propuesta: no comprar nada mientras solo operemos ETF grandes, índices y cripto; **comprar Sharadar antes de
   validar cualquier estrategia sobre acciones individuales**, y programar 3 bloques en `data/` (C16, C17 y C18 de `docs/TAREAS.md`).

## 1. Qué es el sesgo de supervivencia (con un ejemplo)

Si hoy descargas de Yahoo "las acciones del S&P 500" y haces un backtest desde 2005, solo ves las empresas que
**siguen vivas en 2026**. Lehman Brothers, que se hundió en 2008, no aparece: tu estrategia nunca la compró, así que
nunca perdió con ella. En la vida real, en 2008 tu estrategia **sí** la habría podido comprar (era del índice y
estaba barata) y habrías perdido casi todo. Al revés también pasa: Tesla entró en el S&P 500 en diciembre de 2020;
si usas la lista de hoy, tu backtest la "compra" años antes de que fuera del índice [P4].

Es decir, el universo de hoy es una lista de **ganadores elegidos con información del futuro**. Es el mismo tipo de
error que mirar el precio de mañana, solo que escondido en la lista de símbolos en vez de en las velas.

Hay dos formas del problema, y hay que arreglar las dos:

- **Faltan las deslistadas** (quiebras, compras, fusiones, exclusiones). Sin ellas faltan pérdidas de casi el 100 %
  y también algunas ganancias (las compradas con prima).
- **Falta la pertenencia histórica a un índice**: aunque tengas las deslistadas, si filtras por "está en el S&P 500"
  usando la lista de hoy, vuelves a mirar al futuro.

¿Cuántas faltan? Según QuantRocket, de las acciones de Norteamérica que cotizaban hace 10 años, **cerca del 75 %
ya no cotizan** (en Europa cerca del 50 %) [P5].

## 2. Cuánto infla los resultados (estudios)

| Estudio | Qué midió | Resultado |
| --- | --- | --- |
| Price Action Lab con datos de Norgate [P1] | Momentum: comprar las 10 acciones del S&P 100 con mayor subida a 6 meses, rebalanceo mensual, 1993–2020 | Rentabilidad anual **26 % sin deslistadas → 12,2 % con ellas** (casi la mitad). En el Nasdaq-100: **~46 % → 16,4 %**, y el drawdown máximo pasa de 41 % a más del 83 % |
| Shumway y Warther, *Journal of Finance* 1999 [P2] | Acciones del Nasdaq deslistadas por malos resultados cuyo último retorno falta en CRSP | Ese retorno perdido es grande y negativo; proponen imputar **−55 %**. Tras corregirlo, el "efecto tamaño" del Nasdaq desaparece |
| Shumway, *Journal of Finance* 1997 [P3] | Retornos de deslistado en CRSP | Las bajas por quiebra suelen ser sorpresa y su retorno real falta en la mayoría de casos. Para NYSE/AMEX se le atribuye a menudo un retorno medio de **~−30 %** en bajas por malos resultados, pero **no pude confirmarlo**: el texto completo es de pago y el resumen público no da la cifra |
| Elton, Gruber y Blake 1996 (citado en [P6]) | Fondos de inversión | Sobrestima de **~1,4 % al año** |
| Carhart, Carpenter, Lynch y Musto 2002 [P7] | Fondos de inversión 1962–1995 | Sesgo de **0,07 % al año en muestras de 1 año y ~1 % al año en muestras de más de 15 años** |
| Dimensional 2020 [P8] | Fondos activos de EE. UU. 1991–2020 | Sobrestima el alfa mediano en **0,60 % al año** |
| Estudio sobre el NIFTY Smallcap 250 (India) [P6] | Estrategia sobre pequeñas empresas | Rentabilidad anual **26,17 % → 21,23 %**; Sharpe 1,16 → 1,06 |

Lectura para nosotros:

- En **fondos y carteras amplias** el sesgo es de ~0,5–1,5 % al año: molesto pero no fatal.
- En **estrategias que eligen pocas acciones** (momentum, reversión, rupturas) es **enorme**, porque esas estrategias
  compran justo las acciones raras (las que se han disparado o hundido), que son las que más se deslistan.
  Nuestras estrategias 1–5 y 8 son de ese tipo.
- Cuanto más largo el backtest, más sesgo [P7].

**Cripto** tiene el mismo problema, más fuerte: CoinGecko cuenta que el **53,2 %** de los tokens que ha seguido
(2021–2025) ya no cotizan [C2]. Un universo cripto elegido hoy (BTC, ETH, SOL…) es una lista de supervivientes.

**Índices y ETF grandes**: el precio de un índice (`^GSPC`) o de SPY no tiene este sesgo (el índice ya incluye las
salidas). El problema aparece al **elegir** qué ETF o qué cripto se incluyen en el universo con la lista de hoy.

## 3. Fecha de anuncio frente a ex-date (lo que pide el formato de C3)

El formato de C3 (`data/corporate_actions.py`, PR #24) guarda dos fechas por acción corporativa:
`effective_at` (el ex-date) y `available_at` (cuándo lo supimos). Un ajuste se aplica solo cuando
`max(effective_at, available_at) <= as_of`.

Consecuencia práctica:

- Para **ajustar precios** en el backtest basta el ex-date: antes del ex-date el precio real todavía no ha cambiado,
  así que la fecha de anuncio no cambia el resultado. C3 ya usa `available_at = effective_at` cuando falta (lado
  seguro). **No hace falta pagar por la fecha de anuncio para esto.**
- La fecha de anuncio solo importa para (a) estrategias que operan **con el anuncio** (p. ej. la nº 8, resultados,
  o "comprar tras anunciar un split") y (b) saber si el proveedor publicó **tarde** (después del ex-date).
- Para el **tiempo real** lo correcto es apuntar nosotros la **primera vez que vemos** cada acción corporativa y
  usar `available_at = max(ex-date, primera vez vista)`. Eso es point-in-time de verdad y no cuesta nada.

## 4. Comparativa de fuentes

### Tabla resumen

| Fuente | Cubre | Desde | Deslistadas | Fecha de anuncio | Coste |
| --- | --- | --- | --- | --- | --- |
| **Yahoo** (hoy) | Global, índices, cripto | Varía | **No** [Y1] | No | Gratis, no oficial |
| **Norgate** Platinum | Acciones y ETF de EE. UU. (también Australia y Canadá), índices | 1990 | **Sí** + miembros históricos de índices [N1] | No (marca el split el día antes del ex-date) [N2] | **630 $/año** (346,50 $/6 meses) [N1] |
| **Norgate** Diamond | Igual | 1950 | Sí | No | 787,50 $/año [N1] |
| **Sharadar** Prices | Acciones y fondos (ETF) de EE. UU. | 1998 [S2] | **Sí** [S3] + miembros históricos del S&P 500 [S1] | No encontrada en la documentación pública | **299 $/año** o 39 $/mes, historia completa, uso personal [S1] |
| **Sharadar** Bundle | + fundamentales e inversores | 1998 | Sí | — | 499 $/año o 69 $/mes [S1] |
| **CRSP** (vía WRDS) | Acciones de EE. UU. | 1925 | Sí, con retorno de deslistado | — | Solo uso académico/no comercial; una universidad mediana pagaba >60.000 $/año en 2016 [R1][R2] |
| **Tiingo** Power | Acciones, ETF y fondos de EE. UU. y China, cripto, forex | 30+ años [T1] | Sin confirmar oficialmente | Dividendos sí (`declarationDate`) [T3] | **30 $/mes o 300 $/año**, uso interno [T1] |
| **Massive** (antes Polygon) | Acciones de EE. UU. y OTC, índices, cripto | 2–20+ años según plan [M3] | **Sí** (`active=false`) [M1] | Dividendos sí; splits **no** [M2][M4] | 0 $ (2 años), 29 $ (5), 79 $ (10), **199 $/mes (20+ años)** [M3] |
| **EODHD** All World | 60+ bolsas, incluida Europa; ETF, índices, forex, cripto | 30+ años en EE. UU. [E1] | **Sí, por bolsa** (EE. UU. y Europa) [E2] | Dividendos sí cuando existe (`declarationDate`), a menudo vacío fuera de EE. UU. [E3] | **19,99 $/mes o 199 $/año** [E1] |
| **Databento** | Acciones de EE. UU. (precios); acciones corporativas globales | 2018 [D1][D2] | Sí (sigue los valores tras deslistarse) [D2] | **Sí, point-in-time real** (cada versión del registro) [D2] | Precios: 199 $/mes [D4]; acciones corporativas: desde **299 $/mes** (precio de 2024) [D3] |
| **Gratis**: Alpha Vantage `LISTING_STATUS` | Lista de acciones y ETF deslistados de EE. UU. con fecha | — | Solo la **lista** [F1] | — | Gratis (25 peticiones/día) [F2] |
| **Gratis**: Binance public data | Velas de cripto de Binance | 2017 | Incluye pares ya retirados [C1] | — | Gratis |
| **Gratis**: IBKR (nuestro broker) | Lo que cotiza hoy | — | **No** [I1] | — | Incluido |

### Detalle por fuente

**Yahoo Finance (lo que usamos hoy).** Solo sirve lo que cotiza: los símbolos deslistados casi siempre devuelven
vacío [Y1]. Además, `yfinance` es un envoltorio no oficial de la web de Yahoo y su propia documentación dedica una
página a "reparar" precios con ajustes que faltan o se aplican dos veces [Y2]. Los dividendos vienen ya ajustados por
splits posteriores (C3 ya lo advierte). **Conclusión:** vale para ETF grandes, índices y prototipos; no para validar
estrategias sobre acciones individuales.

**IBKR.** Su API no da históricos de valores que ya no cotizan [I1]. No arregla el sesgo; solo sirve para operar.

**Norgate Data.** Es la referencia entre traders sistemáticos. Platinum incluye deslistadas desde 1990 y la
pertenencia histórica a índices (S&P 500, Nasdaq-100, Russell…) [N1]. Tiene paquete de Python (`norgatedata`) con
precios sin ajustar, ajustados por capital o con dividendos, un identificador permanente (`assetid`, que no cambia
aunque cambie el ticker) y la fecha de última cotización de cada deslistada [N2]. **Inconveniente serio para
nosotros:** el paquete necesita el programa Norgate Data Updater **abierto en Windows**; en Mac o Linux hay que usar
una máquina virtual Windows [N2]. Eso choca con el plan de motor en la nube (normalmente Linux). Prueba gratis de
21 días con 2 años de historia [N3]. No da fecha de anuncio de splits.

**Sharadar (Nasdaq Data Link).** Acciones y fondos de EE. UU. desde 1998, con deslistadas [S2][S3]. El plan
"Prices" incluye las tablas de precios de acciones (`stocks`), de fondos/ETF (`funds`), `actions` (acciones
corporativas), `tickers` (ficha de cada valor, con su vida en bolsa) y `sp500` (altas y bajas del S&P 500) [S1].
Se descarga por API con Python o en bloque (CSV). Licencia personal: no se puede compartir ni redistribuir [S3]; para
uso comercial (fase 7, terceros) hay que pedir precio [S1]. Los precios de acciones vienen ajustados por splits
según QuantRocket [S2]; **no pude confirmar** en documentación pública si la tabla `actions` trae fecha de anuncio
(tratarla como solo ex-date) ni el detalle exacto de las columnas sin ajustar: hay que comprobarlo el primer día de
suscripción, antes de programar el conector.

**CRSP (vía WRDS).** El estándar académico: desde 1925, con identificador permanente (PERMNO) y **retorno de
deslistado** [R3]. Pero WRDS es solo para uso académico y no comercial [R2], y es caro para instituciones [R1]. CRSP
directo se contrata por ventas (sin precio público) [R4]. **No es opción para nosotros** salvo que alguno tenga
acceso universitario, y aun así no se puede usar para operar de verdad [R2].

**Tiingo.** 30 $/mes con todos los símbolos y 30+ años, uso interno [T1]. El endpoint de precios devuelve abiertos y
ajustados más el dividendo y el factor de split del día [T2]; el de dividendos trae `declarationDate` [T3]. Una
comparativa externa marca las deslistadas como "dice que sí" [T4], pero **no lo encontré confirmado por Tiingo**.
Buena opción barata para precios, dudosa para supervivencia.

**Massive (antes Polygon.io).** Conserva las deslistadas, marcadas como inactivas, con su fecha de deslistado; avisa
de que **un ticker puede reutilizarse** por otra empresa [M1]. Los splits van desde 1978 pero **sin fecha de
anuncio** [M2]; los dividendos sí traen `declaration_date` [M4]. Para 20+ años hay que pagar el plan Advanced,
199 $/mes [M3]: caro para lo que necesitamos.

**EODHD.** La más barata con deslistadas: 19,99 $/mes [E1]. Lista las deslistadas **por bolsa**, también europeas
(p. ej. 4.077 en Londres, 1.768 en Xetra, 1.362 en París en septiembre de 2026) [E2]. Los precios se piden con el
mismo endpoint que las activas. Dividendos con fechas de anuncio, registro y pago cuando existen [E3]. **No** da
pertenencia histórica a índices en el plan básico (los constituyentes van en planes superiores) [E1]. Es la opción
si queremos **Europa**.

**Databento.** Lo más riguroso en point-in-time: su API de acciones corporativas guarda **cada versión** de cada
evento con su marca de tiempo, para saber qué se sabía en cada momento [D2]. Pero solo desde mayo de 2018 [D2], sus
velas diarias vienen **sin ajustar** (hay que combinarlas con sus factores) [D5] y el precio total (199 $/mes de
precios + desde 299 $/mes de acciones corporativas) es de nivel profesional [D3][D4]. Demasiado para nuestra fase.

**Opciones gratuitas.**

- Alpha Vantage `LISTING_STATUS&state=delisted` da la **lista** de acciones y ETF deslistados con su fecha [F1].
  Sirve para **detectar** qué falta en Yahoo, no para tener sus precios.
- Massive Basic (gratis) incluye deslistadas, pero solo 2 años [M3]: inútil para walk-forward largo.
- Para cripto, el archivo público de Binance publica velas mensuales y diarias de todos los símbolos [C1], incluidos
  pares ya retirados; es la mejor opción gratuita para un universo cripto sin supervivientes.

## 5. Qué necesita el código (lo que falta hoy en `data/`)

Comprar datos no basta: el motor tiene que **usarlos** bien. Hoy faltan cuatro cosas:

1. **Universo point-in-time.** Una función "¿qué valores existían (o estaban en el índice) en la fecha X?". Sin esto,
   aunque tengamos las deslistadas, alguien elegirá el universo con la lista de hoy.
2. **Identificador permanente.** `Instrument` se identifica por `symbol`, y los tickers se **reutilizan** [M1]. Hace
   falta una tabla que mapee "valor permanente ↔ ticker en cada periodo" (Sharadar `tickers`, Norgate `assetid`).
3. **Deslistado como evento.** Cuando un valor deja de cotizar, el motor debe **cerrar la posición** con el último
   precio (o el pago de la compra). Si el proveedor no da ese retorno final y el deslistado fue por malos resultados,
   usar una hipótesis pesimista **según la bolsa** en vez de 0 %: **−55 % en Nasdaq** (Shumway y Warther [P2],
   confirmado en su resumen) y **~−30 % en NYSE/AMEX** (atribuido a Shumway 1997 [P3], **sin confirmar**: el
   texto completo es de pago). Para otras bolsas o si no se sabe, usar el valor más pesimista, −55 %.
4. **Conector del proveedor** que entregue velas **sin ajustar** (`RawBar`, como hoy) y acciones corporativas en el
   formato de C3 (`CorporateAction.from_ex_date`, o el CSV de `load_actions_csv` con `symbol, ex_date, kind, value`
   y `available_at` opcional). Ojo: C3 espera el dividendo en acciones de **antes** del ex-date; Sharadar, EODHD
   (`unadjustedValue`) y Massive dan el importe original, pero hay que verificarlo con un caso conocido (p. ej. el
   split 4×1 de AAPL de 2020).

## Propuesta concreta

### Qué comprar y cuándo

| Momento | Acción | Coste |
| --- | --- | --- |
| **Ahora** (Etapa 1–2, estrategias sobre ETF grandes, índices y cripto) | **No comprar nada.** Seguir con Yahoo para ETF/índices y CCXT para cripto, pero **marcar en el informe de validación** cuándo el universo se eligió con la lista de hoy. Añadir el archivo público de Binance para cripto | 0 $ |
| **Antes de validar cualquier estrategia sobre acciones individuales** (momentum relativo entre acciones, rupturas, resultados) | Comprar **Sharadar "Prices", historia completa, licencia personal**: acciones + ETF de EE. UU. desde 1998, deslistadas, acciones corporativas y S&P 500 histórico | **299 $/año** (o 39 $/mes para probar un mes) [S1] |
| Si queremos **Europa** | Añadir **EODHD EOD All World** | 199 $/año (19,99 $/mes) [E1] |
| Si necesitamos antes de 1998 o miembros históricos de Nasdaq-100/Russell | Cambiar a **Norgate Platinum**, sabiendo que obliga a tener Windows encendido | 630 $/año [N1] |
| Fase 7 (ofrecerlo a terceros) | Licencia comercial (Sharadar/EODHD piden precio aparte) | A consultar |

Por qué Sharadar y no Norgate: cuesta menos de la mitad (299 $ frente a 630 $), funciona por API desde cualquier
sistema (nuestro motor irá a la nube) y trae las tablas que necesitamos (`tickers`, `actions`, `sp500`, ETF). Norgate
es mejor si hiciera falta historia antes de 1998 o más índices, pero su dependencia de Windows es un problema para el
servidor. CRSP queda descartado por licencia.

**Decisión de Carlos y Sebastián** (no la tomo yo): si se compra ya, al acabar la Etapa 1, o solo cuando una
estrategia sobre acciones individuales vaya a validación.

### Bloques propuestos (dueño: Carlos, módulo `data/`)

Dependen de C3 (PR #24) en `main`. El coordinador los pasará a `docs/TAREAS.md`.

| ID | Bloque | Rama | Qué entregar |
| --- | --- | --- | --- |
| **C16** | `data/` universo point-in-time | `feat/data-universo` | `data/universe.py`: `Listing` (id permanente, ticker, clase de activo, bolsa, primera y última fecha de cotización, motivo de baja) y `UniverseSource` con `members(as_of)` (valores que cotizaban y ya se conocían en `as_of`) y `index_members(index, as_of)` (pertenencia histórica a un índice; leer el futuro → `LookAheadError`). Fuente en memoria + carga desde CSV. Mapa id permanente ↔ ticker por periodo para tickers reutilizados. Tests: una empresa deslistada en 2008 aparece en 2007 y no en 2009; un ticker reutilizado da dos `Listing` distintos |
| **C18** | `data/` conector Sharadar | `feat/data-sharadar` | `data/sources/sharadar.py`: lee la exportación en bloque (CSV) de `stocks`, `funds`, `actions`, `tickers` y `sp500` → `RawBar` **sin ajustar**, `CorporateAction` (splits y dividendos con `from_ex_date`) y `Listing` de C16. Sin red en los tests (CSV de ejemplo pequeños en `tests/`). Clave en `.env`, nunca en el repo. Test de control: el split 4×1 de AAPL (31-08-2020) ajustado con C3 da una serie continua. Si se elige EODHD, el mismo bloque con `data/sources/eodhd.py` |
| **C17** | `data/` deslistados y aviso de sesgo | `feat/data-deslistados` | Evento de deslistado con último precio y retorno final (si falta y el motivo es de malos resultados: parámetro `delisting_return_default` **por bolsa** en `config/data.example.yaml`: `NASDAQ: -0.55` [P2], `NYSE`/`AMEX: -0.30` [P3, sin confirmar, PROVISIONAL], `default: -0.55`). Comprobación `survivorship_check(universe, as_of)` que avise si el universo de un backtest se eligió con la lista de hoy. Para cripto: lector del archivo público de Binance. **Avisar en el PR a Sebastián**: el motor (S13) tendrá que consumir el evento para cerrar posiciones |

Cambios en `config/` que traerían estos bloques (provisionales):

```yaml
# config/data.example.yaml
survivorship:
  provider: sharadar          # sharadar | eodhd | norgate | none
  delisting_return_default:   # solo bajas por malos resultados sin precio final
    NASDAQ: -0.55   # Shumway y Warther (1999) [P2], confirmado en el resumen
    NYSE: -0.30     # Shumway (1997) [P3], PROVISIONAL: sin confirmar (texto completo de pago)
    AMEX: -0.30     # igual que NYSE, PROVISIONAL
    default: -0.55  # otras bolsas o desconocida: el valor más pesimista
  warn_if_universe_is_current: true
```

### Riesgos y límites que quedan

- Ninguna fuente barata es perfecta: errores sueltos en precios antiguos, fusiones mal enlazadas y dividendos
  especiales. Hay que revisar a mano unos cuantos casos famosos (Lehman 2008, Enron 2001, AAPL 2020, GE 2021).
- Sharadar empieza en 1998: el walk-forward de acciones tendrá ~28 años, suficiente para nuestros horizontes.
- La licencia personal no permite enseñar los datos a terceros (fase 7).
- Lo que no encontré: si la tabla `actions` de Sharadar trae fecha de anuncio; si Tiingo incluye deslistadas;
  el precio actual de las acciones corporativas de Databento (solo el "desde 299 $/mes" de 2024).

## Fuentes

Estudios y ejemplos

- [P1] Price Action Lab, momentum S&P 100 y Nasdaq-100 con y sin deslistadas (datos Norgate): https://priceactionlab.com/Blog/?p=51671
- [P2] Shumway y Warther (1999), "The Delisting Bias in CRSP's Nasdaq Data…", *Journal of Finance*: https://ideas.repec.org/a/bla/jfinan/v54y1999i6p2361-2379.html
- [P3] Shumway (1997), "The Delisting Bias in CRSP Data", *Journal of Finance*: https://scholarsarchive.byu.edu/facpub/9278
- [P4] FXStreet, ejemplo de Tesla y Lehman con el S&P 500 histórico: https://www.fxstreet.com/analysis/how-many-stocks-in-the-sp-500-202510160541
- [P5] QuantRocket, cuántos datos faltan por supervivencia: https://www.quantrocket.com/blog/survivorship-bias
- [P6] Estudio NIFTY Smallcap 250 (cita también a Elton, Gruber y Blake 1996): https://arxiv.org/pdf/2603.19380
- [P7] Carhart, Carpenter, Lynch y Musto, "Mutual Fund Survivorship": https://pages.stern.nyu.edu/~jcarpen0/pdfs/CarhartCarpenterLynchMusto.pdf
- [P8] Dimensional, "Why Worry About Survivorship Bias?": https://www.dimensional.com/us-en/insights/why-worry-about-survivorship-bias

Proveedores

- [Y1] MarketParquet, límites de yfinance para backtests: https://marketparquet.com/guides/yfinance-limitations-backtesting
- [Y2] yfinance, reparación de precios: https://ranaroussi.github.io/yfinance/advanced/price_repair.html
- [I1] IBKR, datos históricos no disponibles: https://www.interactivebrokers.com/docs/tws-api/doc/market-data-historical/historical-data-limitations/unavailable-historical-data
- [N1] Norgate, paquetes y precios: https://norgatedata.com/stockmarketpackages.php
- [N2] Paquete de Python `norgatedata`: https://pypi.org/project/norgatedata/
- [N3] Norgate, prueba gratuita: https://norgatedata.com/subscribe/freetrial.php
- [S1] Sharadar, precios y tablas por plan: https://sharadar.com/subscribe
- [S2] QuantRocket, catálogo de datos (Sharadar desde 1998, ajustado por splits): https://docs-2-4--quantrocket.netlify.app/data
- [S3] QuantRocket, Sharadar (deslistadas incluidas, licencia personal): https://quantrocket.com/pricing/data/sharadar
- [R1] CRL, ficha de WRDS (coste institucional): https://edesiderata.crl.edu/node/1360
- [R2] Harvard Business School, condiciones de WRDS: https://www.library.hbs.edu/Find/Databases/WRDS-Wharton-Research-Data-Services
- [R3] CRSP en WRDS (PERMNO/PERMCO): https://wrds-www.wharton.upenn.edu/documents/1145/CRSP-Data-on-WRDS.pdf
- [R4] Morningstar, productos de datos de CRSP: https://indexes.morningstar.com/research-data-products
- [T1] Tiingo, precios: https://www.tiingo.com/about/pricing
- [T2] Tiingo, documentación de fin de día: https://www.tiingo.com/documentation/end-of-day
- [T3] Tiingo, dividendos: https://www.tiingo.com/documentation/corporate-actions/dividends
- [T4] Business Quant, comparativa de 12 APIs de fin de día: https://businessquant.com/resources/eod-stock-data-apis
- [M1] Massive, qué hace con las deslistadas: https://massive.com/knowledge-base/article/what-does-massive-do-with-delisted-tickers
- [M2] Massive, splits: https://massive.com/docs/rest/stocks/corporate-actions/splits.md
- [M3] QVeris, planes de Massive/Polygon 2026: https://api.qveris.ai/guides/polygon-pricing-optimized
- [M4] Massive, dividendos: https://massive.com/docs/rest/stocks/corporate-actions/dividends
- [E1] EODHD, precios: https://eodhd.com/pricing
- [E2] EODHD, datos de empresas deslistadas: https://eodhd.com/financial-apis/review-delisted-stock-companies-data
- [E3] EODHD, API de splits y dividendos: https://eodhd.com/financial-apis/api-splits-dividends y campos en https://rdrr.io/cran/eodhdR2/man/get_dividends.html
- [D1] Databento, catálogo US Equities: https://databento.com/catalog/us-equities
- [D2] Databento, acciones corporativas (point-in-time, desde 2018): https://databento.com/docs/venues-and-datasets/corporate-actions
- [D3] Databento, lanzamiento de acciones corporativas (desde 299 $/mes): https://databento.com/blog/corporate-actions
- [D4] Databento, plan Standard de US Equities (199 $/mes): https://databento.com/blog/introducing-databento-us-equities
- [D5] Databento, precios de cierre sin ajustar: https://databento.com/docs/examples/equities/closing-prices
- [F1] Macroption, deslistadas en Alpha Vantage: https://www.macroption.com/alpha-vantage-delisted-stocks/
- [F2] Alpha Vantage, límites del plan gratuito: https://www.alphavantage.co/support/api-key
- [C1] Binance, datos públicos: https://github.com/binance/binance-public-data/
- [C2] CoinGecko, criptomonedas fallidas: https://www.coingecko.com/research/publications/how-many-cryptocurrencies-failed
