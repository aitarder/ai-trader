# `data/`

**Dueño:** Carlos · **Revisor:** Sebastián · **Bloque:** C1, C3 (ver `docs/TAREAS.md`)

Descarga, limpieza y almacenamiento point-in-time de velas OHLCV. Entrega `core.contracts.Bar` a los demás módulos.

## Cómo fluye un dato

```
fuente (Yahoo / CCXT / CSV) → RawBar fechada por CIERRE en UTC
   → limpieza (descarta defectuosas y velas sin cerrar, no repara nada)
   → Bar con available_at = cierre + retraso del tipo de activo
   → BarStore (Parquet, solo añadir: nunca sobrescribe)
   → PointInTimeReader (único modo de leer: con "ahora"; pedir el futuro = LookAheadError)
        · adjusted=False → precios reales (broker / simulador)
        · adjusted=True  → splits y dividendos conocidos en "ahora" aplicados (estrategias / director)
```

| Archivo | Qué hace |
| --- | --- |
| `sources/` | Adaptadores: `CsvSource`, `YahooSource` (diario o `yahoo:1h`), `IbkrHistorySource` (`ibkr:1h`), `CcxtSource` (cripto, con paginación) |
| `sessions.py` | Hora real de cierre de cada mercado (con horario de verano) para fechar velas diarias; `hour_bars` da la rejilla de velas de 1 h de la sesión |
| `intraday.py` | C23: velas de 1 h de bolsa: solo dentro de la sesión, fechadas por cierre, `available_at` = cierre + margen (`intraday` en `config/data*.yaml`) |
| `cleaning.py` | Validación, duplicados, velas sin cerrar, saltos sospechosos y `available_at` |
| `store.py` | `BarStore` de solo añadir, backends Memoria/Parquet y `PointInTimeReader` (opción `adjusted=True`) |
| `corporate_actions.py` | C3: `CorporateAction` (split, contra-split, dividendo), fuente en memoria, CSV, ajuste point-in-time y `AdjustedReader` |
| `splits.py` | Tramos train / validación / fuera de muestra con embargo; el OOS va cerrado con llave |
| `universe.py` | C16: universo point-in-time: `Listing` (id permanente), `MemoryUniverse.members(as_of)`, `resolve(symbol, as_of)` para tickers reutilizados y `load_universe_csv` |
| `delisting.py` | C17: `DelistingEvent` (último precio y retorno final; `delisting_return_default` por bolsa si falta y fue por malos resultados) y `survivorship_check` (aviso de universo elegido con la lista de hoy) |
| `sources/binance_public.py` | C17: lector del archivo público de Binance (pares, incluidos retirados, y velas diarias); sin red en los tests |
| `config.py` | Carga `config/data.yaml` (o `config/data.example.yaml`) |
| `ingest.py` | Tubería completa y comando de terminal |

## Uso (en la carpeta del repo)

```powershell
pip install -e ".[dev,data,sources]"
python -m data.ingest --symbol SPY --asset etf --exchange ARCA --source yahoo --start 2015-01-01
python -m data.ingest --symbol BTC/USDT --asset crypto --currency USDT --source ccxt:kraken --start 2020-01-01
```

Velas de 1 h de acciones y ETF (C23), con la misma sintaxis que cripto (`ccxt:<exchange>:1h`; el símbolo va aparte):

```powershell
python -m data.ingest --symbol SPY --asset etf --exchange ARCA --source yahoo:1h --start 2025-01-01   # ~730 días como máximo
python -m data.ingest --symbol SPY --asset etf --exchange ARCA --source ibkr:1h --start 2022-01-01    # TWS/Gateway abierto
```

**Un activo = un marco temporal por almacén**: SPY diario y SPY de 1 h se mezclarían en el mismo archivo. Para 1 h usa otro
`store_path` (copia `config/data.example.yaml` a otro archivo, cambia `store_path` y pásalo con `--config`).

Los datos quedan en `data_store/bars/` (ignorado por git). Para leerlos desde código:

```python
from data.config import load_data_config
from data.corporate_actions import load_actions_csv
from data.store import BarStore, ParquetBackend, PointInTimeReader

config = load_data_config()
store = BarStore(ParquetBackend(config.store_path))
reader = PointInTimeReader(store)
bars = reader.latest(instrument, as_of=ahora, count=200)  # precios reales (para el broker)

# corporate_actions_path puede ser None y el CSV no viene de serie: créalo (columnas en load_actions_csv)
acciones = load_actions_csv(config.corporate_actions_path, store.instruments(), sessions=config.sessions)
ajustado = PointInTimeReader(store, adjusted=True, actions=acciones)
bars = ajustado.latest(instrument, as_of=ahora, count=200)  # listo para BaseStrategy.on_bars
```

## Sesgos y límites conocidos (léelos antes de fiarte de un backtest)

- **Supervivencia:** Yahoo y los exchanges solo listan lo que existe hoy. Un universo elegido "hoy" excluye empresas
  quebradas o deslistadas y sobrevalora resultados. Pendiente: universo histórico point-in-time (fuente de pago o IBKR).
- **Precios sin ajustar:** se guardan así a propósito (los ajustados "de hoy" filtran el futuro). El ajuste se hace
  al leer y solo con lo conocido en ese momento (`adjusted=True`, bloque C3): una acción se aplica cuando ya ocurrió
  (`effective_at`) y ya se sabía (`available_at`). Cada día del backtest ve la serie que habría visto ese día.
- **La vela de hoy en Yahoo:** la misma tarde, unas 2 de cada 100 velas diarias llegan con la apertura o el cierre un
  pelo fuera del rango del día, y Yahoo lo corrige después. La fuente estira el máximo o el mínimo lo justo (`day_range`,
  hasta un 1 %) para que ese valor no se quede sin decidir. La limpieza sigue sin reparar nada: lo demás se descarta.
- **Acciones corporativas:** de momento se cargan a mano (`config/data`: `corporate_actions_path`, un CSV con
  `symbol,ex_date,kind,value[,available_at]`). Sin `available_at` se usa el propio ex-date. Los dividendos van en
  acciones de antes del ex-date (Yahoo los da ya ajustados por splits posteriores: hay que deshacerlo). Fuente real
  pendiente de I2. Sin retenciones fiscales, spin-offs ni cambios de símbolo. Cripto, forex, futuros e índices no
  tienen acciones corporativas.
- **Splits en vivo:** Yahoo reescala todo su pasado cuando un valor hace un split. El motor lo nota al comparar con lo
  guardado y reescala esas velas (`BarStore.rescale`, única excepción a "solo añadir"; `engine/live_splits.py`). No hace
  falta apuntarlos en el CSV. Los datos bajados con `data.ingest` para backtests no pasan por ahí.
- **`available_at` estimado:** para datos históricos no sabemos cuándo los publicó el proveedor; usamos cierre +
  retraso conservador (`config/data.example.yaml`). Los días de cierre anticipado se fechan a la hora normal (lado seguro).
- **Revisiones del proveedor:** se conserva la primera versión y se cuentan los conflictos.
- **Sin costes:** spreads y comisiones históricos no están aún; los modela `risk/costs.py` (Sebastián).
