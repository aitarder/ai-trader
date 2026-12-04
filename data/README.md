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
```

| Archivo | Qué hace |
| --- | --- |
| `sources/` | Adaptadores: `CsvSource`, `YahooSource` (diario), `CcxtSource` (cripto, con paginación) |
| `sessions.py` | Hora real de cierre de cada mercado (con horario de verano) para fechar velas diarias |
| `cleaning.py` | Validación, duplicados, velas sin cerrar, saltos sospechosos y `available_at` |
| `store.py` | `BarStore` de solo añadir, backends Memoria/Parquet y `PointInTimeReader` |
| `splits.py` | Tramos train / validación / fuera de muestra con embargo; el OOS va cerrado con llave |
| `config.py` | Carga `config/data.yaml` (o `config/data.example.yaml`) |
| `ingest.py` | Tubería completa y comando de terminal |

## Uso (en la carpeta del repo)

```powershell
pip install -e ".[dev,data,sources]"
python -m data.ingest --symbol SPY --asset etf --exchange ARCA --source yahoo --start 2015-01-01
python -m data.ingest --symbol BTC/USDT --asset crypto --currency USDT --source ccxt:kraken --start 2020-01-01
```

Los datos quedan en `data_store/bars/` (ignorado por git). Para leerlos desde código:

```python
from data.store import BarStore, ParquetBackend, PointInTimeReader

reader = PointInTimeReader(BarStore(ParquetBackend(config.store_path)))
bars = reader.latest(instrument, as_of=ahora, count=200)  # listo para BaseStrategy.on_bars
```

## Sesgos y límites conocidos (léelos antes de fiarte de un backtest)

- **Supervivencia:** Yahoo y los exchanges solo listan lo que existe hoy. Un universo elegido "hoy" excluye empresas
  quebradas o deslistadas y sobrevalora resultados. Pendiente: universo histórico point-in-time (fuente de pago o IBKR).
- **Precios sin ajustar:** se guardan así a propósito (los ajustados filtran el futuro). Los splits aparecen como
  saltos sospechosos en el informe; falta aplicar ajustes corporativos point-in-time antes de las estrategias.
- **`available_at` estimado:** para datos históricos no sabemos cuándo los publicó el proveedor; usamos cierre +
  retraso conservador (`config/data.example.yaml`). Los días de cierre anticipado se fechan a la hora normal (lado seguro).
- **Revisiones del proveedor:** se conserva la primera versión y se cuentan los conflictos.
- **Sin costes:** spreads y comisiones históricos no están aún; los modela `risk/costs.py` (Sebastián).
