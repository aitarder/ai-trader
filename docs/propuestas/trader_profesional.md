# Propuesta: que el bot opere como un trader profesional

> Propuesta para que Sebastián y Carlos decidan. **No cambia código ni config.** 14 dic 2026.

## Resumen en 5 líneas

1. Lo que más frena al bot ya no es la votación: es el **kill-switch**. En el backtest (14 ETF, jun 2020 → ago 2026), el bot salta al 10 % de caída en abril de 2024 y **no vuelve a operar en 2,5 años**.
2. Las 3 estrategias ★ **pierden incluso antes de costes**. Con 10.000 $ y posiciones pequeñas, los costes se llevan un **0,4–0,6 % por operación**.
3. Hay dos cambios baratos que mejoran el resultado: la **abstención**, que ya aprobasteis (decisión #26) pero que en la config sigue en `false`, y el **tamaño fijo**, que da el riesgo completo cuando la operación pasa el umbral en vez de escalarlo con la probabilidad.
4. Con esos dos cambios, en el tramo que no se usó para elegirlos (jul 2023 → ago 2026), el bot hace **67 operaciones al año** con un Profit Factor de 1,3 y un **+3,7 % anual**. Comprar SPY y no hacer nada da muchísimo más (+175 % en todo el periodo). Todavía **no hay una ventaja demostrada**.
5. Ninguna configuración garantiza operar "genial". Lo honesto es pedir más operaciones **con una ventaja que se pueda medir** y aceptar que se opere menos cuando esa ventaja no existe.

## Qué se midió

- **Datos:** velas diarias ajustadas de SPY, QQQ, IWM, DIA, GLD, TLT, EEM, EFA, XLE, XLF, XLK, XLV, XLU y XLP, sacadas de un CSV público. El motor real no ha cambiado (`run_backtest`). En las pruebas el kill-switch se subió al 50 % para poder ver el periodo entero; esto es **solo para investigar**.
- **Script:** se guardó fuera del repositorio. Si alguno lo quiere, se puede convertir en `tools/`.

| Variante (jun 2020 → ago 2026) | Ops/año | Acierto | Profit Factor | Anual | DD máx. | Coste/op |
| --- | --- | --- | --- | --- | --- | --- |
| Hoy (kill-switch 10 %) | 16,5* | 23 % | 0,41 | −1,5 % | 10,3 % | 0,59 % |
| Hoy, sin kill-switch | 36 | 29 % | 0,61 | −2,1 % | 14,2 % | 0,57 % |
| + abstención (#26) | 47 | 35 % | 0,81 | −1,6 % | 13,1 % | 0,47 % |
| + abstención + umbral 0,52 | 64 | 35 % | 0,97 | −0,3 % | 12,6 % | 0,49 % |
| **+ abstención + tamaño fijo** | **56** | **35 %** | **1,14** | **+1,7 %** | **10,2 %** | **0,42 %** |
| + abstención + cortos | 52 | 34 % | 0,76 | −2,4 % | 17,3 % | 0,47 % |
| + abstención + tsmom y breakout | 46 | 36 % | 0,93 | −0,4 % | 13,0 % | 0,48 % |
| + abstención + plan 2R y tamaño por volatilidad (S35) | 1,4 | 33 % | 0,21 | −0,2 % | 1,0 % | 0,41 % |

\* Todas sus operaciones son anteriores a abril de 2024. Desde entonces el kill-switch lo deja parado.

**Fuera de muestra** (abstención + tamaño fijo, elegido con el tramo 2020–2023):

| Tramo | Ops/año | Profit Factor | Anual | Sharpe | DD máx. |
| --- | --- | --- | --- | --- | --- |
| jun 2020 → jun 2023 | 44 | 1,02 | +0,2 % | 0,06 | 10,2 % |
| jul 2023 → ago 2026 | 67 | 1,30 | +3,7 % | 0,59 | 6,6 % |
| Hoy, en jul 2023 → ago 2026 | 47 | 0,77 | −1,5 % | −0,40 | 6,8 % |

**Límites de estas cifras:** son solo ETF y un único reparto entre muestra y prueba, sin walk-forward completo ni CPCV. Además, el periodo 2023–2026 fue muy alcista. Hay que leerlas como una **dirección** a seguir, no como una aprobación.

## La propuesta, punto por punto

### 1. Abstención: activarla ya
- **Ya está decidida** (#26) y el código existe (`abstain_zero_confidence`). Solo falta ponerla a `true` en la config.
- **Efecto medido:** +30 % de operaciones y el Profit Factor sube de 0,61 a 0,81.
- **Qué falta:** comprobar que cada estrategia emite `confidence 0` cuando "no es lo suyo". Es una revisión rápida de Carlos en `strategies/`, no un bloque nuevo.

### 2. Tamaño: decidir si se entra o no, y arriesgar siempre lo mismo
- **Hoy:** el riesgo escala con la probabilidad, (p − 0,55)/(0,75 − 0,55). Como p casi nunca pasa de 0,60, el bot arriesga **un 0,2–0,5 %** en lugar del 2 %. Las posiciones salen tan pequeñas que la comisión mínima de 1 $ y el spread se comen la ventaja; con una posición de 800 $, los costes de ida y vuelta llegan al 0,5–2 %.
- **Propuesta:** si la operación pasa el umbral, se arriesga el riesgo completo. En la práctica es `full_probability = min_probability + 0,01`.
- **Por qué funciona:** el coste por operación baja del 0,47 % al 0,42 % y el Profit Factor pasa de 0,81 a 1,14.
- **Cómo lo hace un profesional:** la confianza decide **si** se entra; el tamaño lo deciden el riesgo fijo y la volatilidad.

### 3. Umbrales: calibrarlos con la validación, no a mano
- Bajar `min_probability` a 0,52 da más operaciones, pero no más ventaja (Profit Factor 0,97). **No lo propongo por ahora.**
- **Método para no sobreajustar:**
  - Cada valor candidato (0,52 / 0,55 / 0,58 y tamaño fijo o escalado) se pasa por `validation/` con walk-forward y purga.
  - Cada prueba se apunta en el `trial_registry`, para que el Sharpe deflactado sepa cuántas se hicieron.
  - Se elige una **meseta**, no el pico: un valor cuyos vecinos también funcionen.
  - Si ninguno aprueba, el bot no opera esa estrategia. Así debe ser.
- **Pocas pruebas:** con ≤ 6 combinaciones es suficiente.

### 4. Kill-switch: que pare, pero que se pueda volver
- **Hoy:** con el 10 % de caída y el 2 % por operación, 5 pérdidas seguidas lo paran **para siempre** si nadie lo toca. Un profesional para, revisa y vuelve con menos tamaño.
- **Propuesta (decidís vosotros la pérdida máxima):**
  - Al 10 %, el bot para y avisa. Sigue así como está decidido.
  - Se añade una **vuelta con medio riesgo** cuando lo aprueben los dos, o de forma automática tras N semanas, si la validación de las estrategias sigue aprobada.
  - Antes del 10 %, a partir del 5 % de caída, el **riesgo por operación baja a la mitad**.
- **Dónde va:** en `risk/`, que es determinista.

### 5. Régimen y selección de estrategias
- Ya existen el filtro de régimen (C13) y el tipo de mercado (C30), pero están **apagados**.
- **Propuesta:** encenderlos solo después de validarlos, con la misma regla de la meseta.
- C28 (selección automática) es la pieza clave: **quitar peso a lo que deja de ganar**. Hoy todas las estrategias pesan siempre lo mismo, aunque pierdan.
- **Añadir estrategias no basta:** tsmom y breakout no mejoraron el resultado (Profit Factor 0,93). Más votos no equivalen a más ventaja.

### 6. Cortos: todavía no
- Con estas estrategias, los cortos empeoran el resultado: el Profit Factor baja de 0,81 a 0,76 y el drawdown sube al 17 %.
- **Alternativa más segura para protegerse de las caídas:** en `risk_off`, reducir el tamaño o pasar a liquidez, o rotar hacia TLT o GLD, que ya están en el universo.
- **Decisión vuestra** (está abierta): yo dejaría `allow_short: false` hasta que una estrategia bajista apruebe la validación por sí sola.

### 7. Plan 2R de S35: no activarlo tal cual
- Con el objetivo de 1σ·√horizonte casi ninguna operación llega a 2R: el bot hace **1,4 operaciones al año**. Si el paper lo tiene activado, esto explicaría por sí solo el "casi no opera".
- **Propuesta:** que el objetivo salga de los niveles clave (C30) o del trailing, en lugar de 1σ, o bajar la exigencia a 1,5R. Hay que validarlo antes de activarlo.

### 8. La IA con "criterio propio", pero dentro de límites
- El principio 6 dice que Claude **no da órdenes**. Propongo mantenerlo, porque es lo que hace el backtest reproducible.
- **Dónde sí aporta "libre albedrío" sin romper nada:**
  - **Veto o reducción:** Claude puede proponer "no entrar" o "medio tamaño" con un motivo, por ejemplo una noticia rara o un dato macro. **Nunca** puede proponer entrar ni aumentar el tamaño. Una veto mal hecho solo cuesta una oportunidad.
  - **Modo sombra 3 meses:** sus vetos se guardan sin aplicarse y se mide si habrían mejorado el resultado. Solo se activan si la medición lo demuestra.
  - **Investigador:** propone variantes de estrategia y umbrales, y `validation/` decide. Esto ya lo hace S21.
- Esto se parece a un trader profesional dentro de una mesa: tiene criterio propio, pero dentro de límites de riesgo que no puede saltarse.

## Qué decidir (por orden)

1. **Activar la abstención** en la config. Ya está decidido (#26); solo hay que aplicarlo.
2. **Tamaño fijo cuando se entra** (sí o no).
3. **Kill-switch con vuelta a medio riesgo y freno al 5 %** (sí o no, y con qué números).
4. **Plan 2R:** dejarlo apagado hasta tener objetivos por niveles.
5. **Cortos:** seguir con `false`, y en `risk_off`, liquidez o refugio.
6. **IA:** solo veto o reducción, con 3 meses en sombra.
7. Lanzar la **validación walk-forward** de los puntos 1–2 con datos de Yahoo en la Surface (`tools.validar_todo`) antes de tocar el paper.
