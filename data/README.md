# `data/`

**Dueño:** Carlos · **Revisor:** Colega · **Fase:** 1

Descarga, limpieza y almacenamiento point-in-time (Parquet/DuckDB). Splits train/validation/out-of-sample.
Tipos que cruzan módulos: `core/contracts.py` (la conversión está en `data/bridge.py`). Detalle en `docs/ARQUITECTURA.md`.

> Primera versión aportada por el colega (PR "Fase 1: capa data/"); Carlos, como dueño, decide qué se queda.

## Piezas

```text
data/
  providers/   interfaz común (Protocol) + Yahoo (yfinance) + sintético (tests, offline)
  schema.py    esquema canónico de barras y acciones corporativas, con validación
  calendar.py  sesiones NYSE, festivos, cierres anticipados, cambio de hora
  adjust.py    ajuste por splits/dividendos calculado al leer (nunca guardado)
  store.py     Parquet por símbolo + vistas DuckDB + registro de revisiones del proveedor
  quality.py   controles de calidad (ERROR = no usar el símbolo; WARNING = revisar)
  splits.py    train / validation / OOS bloqueado / walk-forward con purga y embargo
  bridge.py    DataFrame → core.contracts.Bar (lanza LookAheadError si se pide el futuro)
  pipeline.py, cli.py, config.py
config/data.yaml   universo, fechas de corte y umbrales (versionado)
```

## Uso

```bash
pip install -e ".[dev,data,yahoo]"
aitrader-data ingest                                     # universo de config/data.yaml desde Yahoo
aitrader-data ingest --provider synthetic --symbols SPY  # sin red, para probar
aitrader-data check                                      # control de calidad de lo guardado
aitrader-data splits --symbol SPY                        # particiones (sin enseñar el OOS)
aitrader-data query "select symbol, count(*) from bars group by 1"
```

Los datos se guardan en `data_store/` (ignorado por git).

## Decisiones de diseño (y por qué)

| Decisión | Por qué |
|---|---|
| Guardar precios **sin ajustar** + splits/dividendos aparte; ajustar al leer | El precio ajustado de 2010 cambia cada vez que hay un dividendo en 2026. Guardarlo ajustado reescribe la historia y mezcla información futura. |
| `available_at` = cierre de la sesión en UTC (calendario real) | Barrera anti look-ahead: `store.load(..., as_of=t)` solo devuelve lo que existía en `t`, y el ajuste solo usa acciones corporativas ya conocidas. |
| `session` = fecha local del mercado, sin zona | Evita el bug clásico de convertir a UTC y desplazar la barra al día siguiente. Se detecta en `quality` (barras en fin de semana / festivo). |
| No se ingiere la sesión en curso | Una barra diaria intradía es incompleta: usarla en backtest es look-ahead. |
| Revisiones del proveedor se registran en `revisions/`, no se pisan en silencio | Yahoo corrige datos retroactivamente; hay que poder auditar qué se sabía y cuándo. |
| Escritura atómica (fichero temporal + rename) | Un corte a mitad de escritura no deja un Parquet corrupto. |
| Proveedor detrás de un `Protocol` | yfinance es no oficial; cambiar a Polygon/Tiingo/Alpaca/EODHD no toca el resto del sistema. |
| Particiones por tiempo con purga + embargo | Las series no son i.i.d.; si la etiqueta mira 5 días adelante, las últimas 5 sesiones de train "ven" validación. |
| OOS bloqueado con variable de entorno + log de accesos | Cada vez que miras el OOS y decides algo, deja de ser OOS. El contador de accesos debe reportarse con cualquier resultado. |

## Controles de calidad

Duplicados · precios ≤0/NaN · volumen negativo · OHLC incoherente · sesiones faltantes
según calendario NYSE · barras en días sin mercado (zona horaria) · `available_at` futuro
o inconsistente · saltos >25 % sin split registrado (y patrón de split no reportado) ·
split registrado que no cuadra con el precio (datos ya ajustados) · dividendos absurdos ·
precios congelados · volumen 0.

ERROR ⇒ el símbolo no debe usarse. WARNING ⇒ revisar (un crash real puede ser legítimo).

## Sesgos y riesgos abiertos (leer antes de confiar en un resultado)

1. **Sesgo de supervivencia**: Yahoo solo tiene tickers vivos hoy. El universo inicial son
   ETFs longevos, lo que lo reduce pero no lo elimina (ETFs cerrados no aparecen). Para
   acciones individuales hará falta una fuente con deslistados (p. ej. CRSP, Norgate, Sharadar).
2. **Datos de Yahoo**: no oficiales, sin SLA, con revisiones retroactivas y límites de peticiones.
   Aceptable para investigación; no para ejecución real.
3. **Precios ajustados solo para retornos**: no usar su nivel para filtros de precio ni sizing.
4. **Cambios de ticker / fusiones**: aún no se gestionan (no hay mapa de identificadores
   permanentes). Pendiente cuando entren acciones individuales.
5. **Costes y spreads**: los datos diarios no incluyen bid/ask. El modelo de costes va en `risk/`
   (fase 2) y debe ser conservador.
6. **Fechas de corte**: train ≤2016, validation 2017–2020, OOS bloqueado ≥2021. Cambiarlas
   después de ver resultados es sobreajuste.
7. **Dividendos de Yahoo ajustados por split**: el código asume que lo están; se valida con
   `quality` pero conviene revisar algún caso real (p. ej. AAPL 2020).
8. **pandas en vez de Polars**: DECISIONES #2 dice Polars + DuckDB + Parquet. Esta versión usa pandas
   (+ DuckDB + Parquet) porque `exchange_calendars` y `yfinance` devuelven pandas. Si el equipo mantiene
   Polars, se migra módulo a módulo sin tocar el formato en disco (Parquet es el mismo).
9. **Dato de Yahoo no verificado en CI**: los tests usan el proveedor sintético y una respuesta simulada
   de yfinance; la descarga real solo se ha probado sin red (falla con error controlado).
