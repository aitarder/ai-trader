# `execution/`

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S4 (ver `docs/TAREAS.md`)

Conexión con IBKR en **paper**: `IbkrBroker` cumple `core.interfaces.Broker` igual que el simulador (S3).

| Archivo | Qué hace |
| --- | --- |
| `ibkr_broker.py` | `IbkrBroker`: envía órdenes, convierte ejecuciones en `Fill`, estado de la cuenta, reconciliación |
| `ibkr_client.py` | Tipos neutros y `IbkrClient` (Protocol): lo único que el broker sabe de IBKR |
| `ib_async_client.py` | Cliente real sobre `ib_async` (`pip install -e ".[ibkr]"`) |
| `ledger.py` | Libro propio del sistema (cash, posiciones, órdenes, ejecuciones vistas) guardado en JSON |
| `settings.py` | `.env` (host, puerto, client id, cuenta) + `config/execution.example.yaml` |

## Cómo se usa

```python
from datetime import UTC, datetime
from execution.ib_async_client import IbAsyncClient
from execution.ibkr_broker import IbkrBroker
from risk.costs import CostModel  # cualquier CostEstimator

# universe = los Instrument del motor: una posición adoptada de IBKR toma de ahí su Instrument (ETF, no "acción")
broker = IbkrBroker(IbAsyncClient(), CostModel(...), universe=universe)  # lee .env y config/execution.example.yaml
broker.configure(allocated_capital=10_000, kill_switch_active=False)
broker.connect(datetime.now(UTC))  # comprueba cuenta paper y reconcilia
```

Requisitos: TWS o IB Gateway abierto con la cuenta **paper**, API activada (puerto 7497 TWS / 4002 Gateway) y
una cuenta paper dedicada al sistema (cualquier posición que no venga de nuestras órdenes es un descuadre).

## Reglas importantes

- **Solo paper**: puertos 7496/4001 y cuentas que no empiecen por `DU`/`DF` se rechazan. Están fijos en el código:
  la config solo puede añadir puertos prohibidos o restringir prefijos, nunca abrir la cuenta real.
- **Libro propio**: el cash empieza en `initial_cash` (o `allocated_capital` de `risk_limits`) y solo cambia con
  ejecuciones reales de nuestras órdenes. No se usa el saldo de la cuenta paper (~1 M$ diluiría el drawdown).
- **Costes**: `Fill.price` es el precio real (ya lleva spread y slippage reales); `Fill.costs` es la comisión
  real de IBKR. Si no llega en `commission_timeout_s`, se usa el `CostEstimator`.
- **Reconciliación**: al arrancar, un descuadre de posiciones impide operar (`ReconciliationError`) hasta que una
  persona lo revise y arranque con `--adoptar-posiciones` (o llame a `adopt_broker_positions(now, motivo)`). En marcha,
  un descuadre que se repite, también tras conectar de nuevo y volver a preguntarlo todo (o una corrección de ejecución
  de IBKR), **detiene** el sistema: anula las entradas vivas, no abre nada nuevo, sí deja cerrar y proteger (nunca más
  de lo que IBKR dice que hay) y `state().kill_switch_active` vale True para que `risk/` bloquee entradas. La detención
  se guarda, sobrevive a reinicios, sale en el diario (y al móvil) y se reanuda igual que un descuadre al arrancar.
- **Ejecuciones de otro día**: IB Gateway solo repite las de hoy. Si el descuadre es justo lo que le faltaba a una orden
  nuestra (un stop que saltó ayer con el ordenador apagado), se da por ejecutada a un precio estimado (el nivel del
  stop), se dice en el diario y se sigue (`_settle_past_executions`).
- **Stop que IBKR no acepta**: se vuelve a intentar (como mucho una vez por minuto), se dice una vez en el diario (y al
  móvil) y otra cuando vuelve a estar puesto. Mientras tanto la posición la vigila el motor en cada vela.
- **Sin duplicados**: cada orden lleva `orderRef` único (`prefijo-<id del libro>-<n>`) guardado ANTES de enviarla;
  solo cuentan las ejecuciones de órdenes de ESTE libro (las de otro libro con el mismo prefijo se ignoran y, si
  dejan posición, las detecta la reconciliación); cada ejecución se cuenta una vez por `execId`; no se envía una
  entrada si ya hay una orden viva en el activo (un REJECTED/LOST que IBKR reabre vuelve a contar como viva).
- **Entrega de `Fill`**: `fills(now)` solo entrega ejecuciones con hora `<= now`. El lote entregado queda en el
  libro hasta `ack_fills()` (el motor lo llama tras apuntarlo y guardar) o la siguiente llamada: si el proceso cae
  antes, el broker nuevo lo vuelve a entregar una vez y el motor descarta lo que ya tenía apuntado.
- **FLAT nunca se descarta**: si hay entradas vivas, las cancela (reintenta si IBKR falla) y cierra lo que haya cuando IBKR lo confirme;
  si el envío del cierre falla, sigue pendiente y se reintenta en la siguiente sincronización.
  `configure(kill_switch_active=True)` cancela las entradas vivas (no los cierres).
- **Cripto**: IBKR no acepta compras a mercado por cantidad, así que va como LMT IOC con límite = último precio
  ± `crypto_limit_slippage`. Si no se ejecuta, no hay posición (el motor lo verá en el siguiente paso).
- **No soportado en v1** (lanza `UnsupportedInstrumentError`): índices (opéralos vía ETF), futuros, forex y
  activos en otra divisa que `base_currency`.
- `now` debe ser la hora real (UTC) cuando se opera contra IBKR: decide el día de `day_start_equity` y el plazo de
  la comisión.
