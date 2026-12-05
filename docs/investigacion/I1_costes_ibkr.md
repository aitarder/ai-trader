# I1 · Costes reales en Interactive Brokers

> Investigación del bloque I1 (Carlos). Fecha: 5 de diciembre de 2026. Precios publicados por IBKR en esa fecha;
> se revisan una vez al año o si IBKR anuncia cambios.
> Objetivo: valores **realistas y algo pesimistas** para la sección `costs` de `config/risk_limits.example.yaml`
> (principio 3: costes reales siempre; un resultado sin costes no cuenta).

## Supuestos

- Cuenta **IBKR Pro, plan Fixed**. El plan Tiered es más barato por acción, pero suma aparte las tasas de bolsa y
  de compensación. Fixed es más simple de modelar y, para nuestro volumen, nunca sale más barato que lo real.
  IBKR Lite no existe para residentes en España.
- Somos residentes en España, así que la cuenta la lleva IBKR Ireland. Moneda base EUR.
- Órdenes a mercado que se ejecutan en la **apertura de la vela siguiente** (así funciona nuestro simulador).
- Tamaños pequeños: con 10.000 € de capital asignado y un 20 % máximo por activo, cada orden ronda los
  500–2.000 €. A estos tamaños **pesan mucho los mínimos por orden**.

## 1. Comisiones (lo que cobra IBKR)

| Mercado | Comisión (plan Fixed) | Mínimo por orden | Máximo |
| --- | --- | --- | --- |
| Acciones y ETF de EE. UU. | 0,005 USD por acción | 1 USD | 1 % del valor |
| Acciones y ETF de Europa (enrutado inteligente) | 0,05 % del valor | 3 € (o 3 £) | — |
| Cripto (Paxos / Zero Hash) | 0,18 % del valor (baja a 0,12 % con mucho volumen) | 1,75 USD | 1 % del valor |
| Divisas (spot) | 0,20 pb × valor | 2 USD | — |
| Futuros CME (E-mini, p. ej. ES) | 0,85 USD de IBKR + ~1,38 USD de bolsa + 0,01–0,02 USD de regulador ≈ **2,24–2,25 USD por contrato** (usamos 2,25) | — | — |
| Micro E-mini (MES, MNQ…) | 0,25 USD de IBKR + tasas de bolsa | — | — |

Fuentes: tabla de comisiones de acciones de IBKR (EE. UU. y Europa), páginas de cripto, divisas y futuros, y la
tabla de tasas que IBKR repercute de CME (enlaces al final).

**Qué no cubre hoy nuestro modelo (`risk/costs.py`):**

1. **El tope del 1 %** en acciones de EE. UU. y en cripto. Solo importa en órdenes diminutas. Al no aplicarlo
   nos equivocamos hacia el lado prudente, así que de momento puede quedarse así.
2. **Acciones europeas.** Cobran un porcentaje con mínimo de 3 €, no un precio por acción. El modelo actual usa
   una sola fila por clase de activo (`stock`) y no puede distinguir AAPL de SAN.MC.
3. **Futuros.** La fila actual pone 0,85 USD, que es solo la parte de IBKR. Faltan unos 1,40 USD de tasas de bolsa
   y regulador por contrato.

## 2. Impuestos y tasas de terceros (no son comisión, pero se pagan)

| Dónde | Qué | Tipo | Cuándo |
| --- | --- | --- | --- |
| España | Impuesto sobre Transacciones Financieras | 0,2 % | Solo compras de empresas españolas cotizadas de más de 1.000 M€ |
| Francia | FTT | 0,4 % (antes 0,3 %; subió en abril de 2025) | Solo compras de empresas francesas de más de 1.000 M€ |
| Italia | FTT | 0,1 % en mercado regulado | Compras de acciones italianas |
| Reino Unido | Stamp duty | 0,5 % | Compras de acciones británicas |
| EE. UU. | Tasa de la SEC (Section 31) | 20,60 USD por millón (≈ 0,002 %) desde el 4 de abril de 2026 | Solo ventas; despreciable |

Estos impuestos son **más grandes que la comisión**. Comprar 1.000 € de Santander cuesta 3 € de comisión más 2 € de
impuesto. En Francia, 3 € + 4 €, y en Reino Unido, 3 £ + 5 £. Un backtest con acciones europeas que no los cuente se
engaña.

## 3. Cambio de divisa (EUR → USD)

Con la cuenta en EUR, operar activos en USD obliga a cambiar moneda. El cambio manual cuesta 0,20 pb con un
**mínimo de 2 USD por conversión**; la conversión automática de IBKR Ireland cuesta un 0,03 %.

- Si cada operación en EE. UU. lleva su propio cambio, a nuestros tamaños el mínimo (2 USD ≈ 1,7 €) se come un
  **0,1–0,35 % por conversión** en órdenes de 500–2.000 € (el doble si se convierte a la ida y a la vuelta).
- **Recomendación:** cambiar una vez un bloque de EUR a USD (o dejar que IBKR mantenga saldo en USD) y operar desde
  ese saldo. Así el cambio se paga una vez y no en cada orden. El motor ya trabaja en la moneda del activo, así que
  no hace falta modelar el cambio por operación. Solo hay que no olvidarlo al hacer el ingreso.

## 4. Spread y slippage (lo que se pierde al ejecutar)

IBKR no añade margen al precio, pero el mercado sí tiene diferencia entre compra y venta (spread). Además, el precio
se mueve entre la decisión y la ejecución (slippage).

- **Acciones grandes de EE. UU.:** un estudio de la Reserva Federal mide un spread efectivo medio de unos **12 pb**
  en las acciones del S&P 1500 entre 2003 y 2017. Pagamos la mitad al entrar y la mitad al salir: ≈ **6 pb por lado**.
  Las acciones pequeñas tienen spreads mucho mayores (estudio de la SEC sobre small caps).
- **La apertura es cara.** Un estudio de 2025–2026 (Goyal, Jegadeesh y Wu, JFQA) encuentra que la subasta de
  apertura es poco líquida y tiene más impacto en precio que la de cierre o el mercado continuo. Como nuestras
  órdenes se ejecutan en la apertura de la vela siguiente, el **slippage debe ser generoso: 10 pb por lado** en
  acciones. Si más adelante ejecutamos al cierre, se puede bajar.
- **Cripto:** en los grandes exchanges, BTC y ETH llegan a tener spreads de menos de 1 pb (Kaiko), pero se amplían
  mucho en momentos de estrés (Kaiko vio triplicarse el slippage de BTC-USD en horas en agosto de 2024). Ejecutamos
  a través de Paxos/Zero Hash, sin datos públicos de su spread. Mantenemos **10 pb + 10 pb** como margen prudente.
- **Divisas:** en los pares principales el spread efectivo está por debajo de 1 pb (estudio de la Reserva Federal
  sobre EBS). Mantenemos 1 + 1 pb.
- **Futuros E-mini:** un tick del ES (0,25 puntos) sobre un índice de unos 6.000 puntos es menos de 0,5 pb. Medio
  tick ≈ 0,2 pb. Dejamos `half_spread` 0,0002 (2 pb) y `slippage` 0,0003 (3 pb), unas 10 veces lo medido, como
  margen prudente para la apertura.

## 5. Ejemplo: lo que cuesta una operación de ida y vuelta

Compra y venta de 1.000 USD en una acción de EE. UU. de 100 USD (10 acciones):

| Concepto | Ida | Vuelta | Total |
| --- | --- | --- | --- |
| Comisión (10 × 0,005 = 0,05 → mínimo 1 USD) | 1,00 | 1,00 | 2,00 |
| Medio spread (6 pb) | 0,60 | 0,60 | 1,20 |
| Slippage en la apertura (10 pb) | 1,00 | 1,00 | 2,00 |
| **Total** | | | **5,20 USD = 0,52 %** |

A este tamaño **el mínimo de comisión pesa más que el spread**. Una estrategia de corto plazo (reversión a la media)
que gane de media un 0,5 % por operación **no tiene ventaja** tras costes. Con órdenes de 2.000 USD, el total baja a
≈ 0,42 %.

## Propuesta concreta

**A) Cambiar ya los valores de `config/risk_limits.example.yaml` (hecho en este PR):**

```yaml
costs:
  stock:  {commission_per_unit: 0.005, commission_min: 1.0,  half_spread: 0.0006, slippage: 0.0010}  # EE. UU., Fixed
  etf:    {commission_per_unit: 0.005, commission_min: 1.0,  half_spread: 0.0003, slippage: 0.0008}
  crypto: {commission_rate: 0.0018,    commission_min: 1.75, half_spread: 0.0010, slippage: 0.0010}  # sin cambios
  future: {commission_per_unit: 2.25,  commission_min: 2.25, half_spread: 0.0002, slippage: 0.0003}  # ES con tasas
  forex:  {commission_rate: 0.00002,   commission_min: 2.0,  half_spread: 0.0001, slippage: 0.0001}  # sin cambios
  index:  {commission_per_unit: 0.005, commission_min: 1.0,  half_spread: 0.0003, slippage: 0.0008}  # = ETF
```

| Clase | Antes | Después | Motivo |
| --- | --- | --- | --- |
| stock | 20 pb (spread + slippage, ida y vuelta) | 32 pb | spread medido (≈ 12 pb) + apertura poco líquida |
| etf | 16 pb (spread + slippage, ida y vuelta) | 22 pb | ejecución en la apertura |
| future | comisión 0,85 USD | 2,25 USD | faltaban las tasas de CME |
| index | 0,05 % de comisión | como un ETF | un índice no se compra directamente: se opera con su ETF |

**B) Bloque nuevo para Sebastián (S8, dueño de `risk/`), añadido en `docs/TAREAS.md`:**
costes por bolsa (comisión en % con mínimo para Europa e impuestos de compra por país). Hasta que exista,
**no meter acciones europeas en el universo**, o meterlas sabiendo que el backtest infravalora sus costes en
≈ 0,3–0,9 % por compra.

**C) Operativa (sin código):** al ingresar dinero, cambiar un bloque a USD una sola vez y no convertir en cada orden.

## Fuentes

- IBKR, comisiones de acciones EE. UU. (Fixed 0,005 USD/acción, mínimo 1 USD, máximo 1 %):
  https://www.interactivebrokers.com/en/pricing/commissions-stocks.php
- IBKR, comisiones de acciones en Europa: https://www.interactivebrokers.com/en/pricing/commissions-stocks-europe.php
  y su página de 3 €/3 £ por operación: https://www.interactivebrokers.ie/en/trading/products-stocks.php
- IBKR, cripto (0,12–0,18 %, mínimo 1,75 USD): https://www.interactivebrokers.com/en/pricing/commissions-cryptocurrencies.php
- IBKR, divisas spot (0,20 pb, mínimo 2 USD): https://www.interactivebrokers.com/en/pricing/commissions-spot-currencies.php
- IBKR, futuros y ejemplo de coste total de un contrato ES: https://interactivebrokers.com/en/index.php?f=49560
- IBKR, tasas de terceros por país: https://ibkb.interactivebrokers.com/article/4017 y
  https://www.interactivebrokers.com/support/faq/content/1112365122
- Tax Foundation, impuestos sobre transacciones financieras en Europa:
  https://taxfoundation.org/data/all/eu/financial-transaction-taxes-europe/
- Société Générale, FTT francesa al 0,4 % desde el 1 de abril de 2025:
  https://www.securities-services.societegenerale.com/de/insights/views/news/financial-transaction-tax/
- KPMG, stamp duty británico del 0,5 %: https://assets.kpmg.com/content/dam/kpmgsites/uk/pdf/2026/02/bank-taxes-in-europe.pdf.coredownload.pdf
- SEC, tasa Section 31 para el año fiscal 2026: https://www.sec.gov/rules-regulations/fee-rate-advisories/2026-2
- Reserva Federal (FEDS 2019-051), spreads efectivos del S&P 1500 y de las divisas en EBS:
  https://www.federalreserve.gov/econres/feds/files/2019051pap.pdf
- SEC, liquidez de las small caps: https://www.sec.gov/marketstructure/research/small_cap_liquidity.pdf
- Goyal, Jegadeesh y Wu, impacto en precio en las subastas de apertura y cierre (JFQA):
  https://jfqa.org/wp-content/uploads/2026/01/25551_Price_Impact.pdf
- Kaiko, spreads de cripto: https://crypto.news/?p=14245733 y
  https://www.kaiko.com/resources/moving-markets-liquidity-and-large-sell-orders
- Coste de cambio de divisa en IBKR: https://financialexpertclass.com/?p=7278 y
  https://www.interactivebrokers.ie/en/index.php?f=50589
