# AI Trader: arquitectura del sistema

> Copia en el repo del documento de arquitectura del proyecto (versión del 4 de diciembre de 2026).
> Es la referencia oficial de cómo va a funcionar el sistema. Si algo aquí cambia, se cambia por Pull Request
> y se anota en `docs/DECISIONES.md`.

## Objetivo y visión

AI Trader será un sistema de trading que corre en la nube con un modelo de Claude, con app de escritorio para Mac y Windows, y que investiga, decide y opera sola en todos los mercados (acciones, ETF, índices y cripto), combinando 10 o más estrategias, simulación Monte Carlo y lectura de noticias y miedo del mercado. Todo pasa por un núcleo de riesgo que puede vetar cualquier operación.

**Qué hará:**

- Analizar datos de mercado, noticias e indicadores de miedo (VIX, sentimiento, put/call) de forma continua.
- Ejecutar un catálogo de 10+ estrategias distintas y repartir el capital entre ellas según el tipo de mercado.
- Usar Monte Carlo para decidir cuánto arriesgar, medir la robustez y simular escenarios extremos.
- Investigar con IA: proponer estrategias y variantes nuevas que solo entran en juego si superan la validación.
- Operar de forma autónoma a través de un broker, primero en simulación (paper trading) y después con dinero real.
- Avisar con notificaciones nativas del ordenador y explicar cada decisión: por qué entró, por qué redujo o por qué se quedó fuera.

**Qué no es:**

- No es una promesa de rentabilidad. El objetivo es un sistema honesto que mide si tiene ventaja real después de costes.
- No es trading de alta frecuencia. Opera en horizontes de horas, días y semanas.
- No es una IA que opera sin control. La IA propone, la validación decide y el riesgo tiene la última palabra.

**Cuándo se considera listo para dinero real (propuesta):** al menos 3 meses de paper trading sin fallos operativos críticos, resultado neto tras costes dentro de lo esperado por el backtest y sin superar nunca el drawdown máximo fijado.

## Requisitos confirmados

Requisitos fijados por el equipo el 4 de diciembre de 2026. Mandan sobre cualquier otra parte del documento.

1. **Backtest como si fuera hoy:** en cada operación simulada el sistema solo ve la información disponible hasta ese momento, nunca datos posteriores.
2. **Backtest y tiempo real a la vez:** durante la fase de entrenamiento, el sistema hace backtests y opera en tiempo real al mismo tiempo.
3. **Votación de estrategias:** la IA analiza todas las estrategias. Si 6 de 10 están de acuerdo y 4 no, aumenta la probabilidad de hacer la operación.
4. **Probabilidad contra Monte Carlo:** el porcentaje de probabilidad que sale de las 10 estrategias se compara con la simulación de Monte Carlo, y el resultado pasa después por el filtro de riesgo.
5. **Machine learning que aprende:** las estrategias y la IA usan machine learning para saber cuándo dar más peso a una u otra, y aprenden de sus errores y ganancias, siempre con precios reales, comisiones y todos los costes.
6. **Walk-forward analysis:** obligatorio en la validación.
7. **Todos los mercados:** acciones, cripto, ETF, índices y el resto de mercados disponibles.
8. **En la nube con Claude:** al terminar el motor, todo el sistema correrá en la nube con un modelo de Claude.
9. **Capital ajustable en pruebas:** desde la fase de prueba se puede ver y ajustar la cantidad con la que opera.
10. **Broker:** Interactive Brokers (IBKR), salvo que haya uno mejor.

## Principios no negociables

Estas reglas están por encima de cualquier optimización o propuesta de la IA.

1. **El riesgo manda.** El módulo de riesgo es determinista (sin IA) y puede bloquear cualquier orden. Ninguna estrategia ni la IA pueden saltárselo.
2. **Nada entra sin validación fuera de muestra.** Toda estrategia o cambio pasa walk-forward con purga, Sharpe deflactado y costes reales antes de operar.
3. **Costes reales siempre.** Comisiones, spread, slippage y gaps se simulan en cada backtest. Un resultado sin costes no cuenta.
4. **Mismo código en simulación y en real.** La estrategia que se prueba es exactamente la que opera.
5. **Todo queda registrado.** Cada decisión guarda sus datos, su motivo y el veredicto de riesgo, para poder auditarla.
6. **Separación motor / interfaz.** El cerebro funciona aunque la ventana esté cerrada; la interfaz solo muestra y controla.
7. **Fases pequeñas.** Cada pieza se construye, se prueba y se revisa antes de pasar a la siguiente.

## Arquitectura general

```text
            ┌──────────┐     ┌──────────────┐
            │  data/   │────▶│ strategies/  │──┐  (votos)
            └──────────┘     └──────────────┘  │
                 │                              ▼
            ┌──────────┐                ┌──────────────┐     ┌──────────┐     ┌────────────┐
            │ events/  │───────────────▶│  portfolio/  │────▶│  risk/   │────▶│ execution/ │──▶ IBKR
            └──────────┘                │ (ML + Monte  │     │ aprueba, │     │ (o simula- │
                                        │   Carlo)     │     │ reduce o │     │  dor con el│
                                        └──────────────┘     │ bloquea) │     │ mismo API) │
                                               ▲             └──────────┘     └────────────┘
            ┌────────────┐   ┌─────────────┐   │                   │
            │ engine_ai/ │──▶│ validation/ │───┘ (solo lo que      ▼
            │ (propone)  │   │ (filtra)    │      pasa validación) diario de decisiones
            └────────────┘   └─────────────┘                       → product_api/ → app/
```

Los datos y las estrategias alimentan al director (portfolio), que propone; el riesgo aprueba, reduce o bloquea antes de que nada llegue al broker. La IA nunca toca las estrategias directamente: sus propuestas pasan antes por la validación. La simulación (backtest y paper trading) sustituye al broker real con el mismo código.

## Módulos del motor

El motor tiene diez módulos independientes, cada uno con una sola responsabilidad y una interfaz clara con los demás.

| Módulo | Qué hace | Lo que entrega | Fase |
| --- | --- | --- | --- |
| `data/` | Descarga, limpia y guarda precios (OHLCV), volumen y costes en Parquet/DuckDB. Cada dato lleva la fecha en que estuvo disponible (point-in-time), para que el backtest solo vea el pasado. Cubre acciones, ETF, índices y cripto. Separa estrictamente entrenamiento, validación y fuera de muestra | Datos limpios y fechados, sin mirar al futuro | 1 |
| `risk/` | Tamaño de posición, límite de pérdida diaria y total, drawdown máximo, exposición y correlación, kill-switch, modelo de costes y slippage | Veredicto por orden: aprobar, reducir o bloquear, con motivo | 1 |
| `strategies/` | Catálogo de 10+ estrategias con una interfaz común | Un voto por activo: comprar, vender o quedarse fuera, con su confianza | 2 y 5 |
| `portfolio/` | El director: recoge el voto de todas las estrategias, un modelo de machine learning pondera cada voto según su historial y el régimen de mercado, calcula la probabilidad de éxito y la compara con Monte Carlo | Probabilidad de la operación, tamaño propuesto y pesos actualizados de cada estrategia | 2 |
| `events/` | Noticias, VIX, put/call, sentimiento, resultados empresariales, IPOs y geopolítica | Eventos estructurados: impacto, dirección, urgencia y confianza | 3 |
| `validation/` | Walk-forward con purga, CPCV, Sharpe deflactado, probabilidad de sobreajuste | Aprobado o rechazado, con informe | 1 |
| `backtest_and_sim/` | Backtest con eventos, estrés de escenarios extremos y paper trading en tiempo real | Resultados y registro de cada decisión | 2 y 4 |
| `execution/` | Conexión con IBKR (y Kraken opcional para más cripto): envía órdenes, sigue su estado y reconcilia posiciones, con el capital asignado que fijes | Órdenes ejecutadas y estado real de la cuenta | 4 |
| `engine_ai/` | Investigación con IA: lee datos y estudios, propone estrategias y variantes, analiza métricas | Propuestas que van a validación, nunca directas a operar | 5 |
| `product_api/` | API local que conecta el motor con la app de escritorio | Datos en vivo, controles y notificaciones para la interfaz | 6 |

La novedad respecto al plan inicial son tres módulos: `portfolio/` (donde vive el Monte Carlo), `validation/` (separado para que nadie lo pueda saltar) y `execution/` (separado del riesgo y de las estrategias).

## Flujo de una decisión

```text
10 estrategias votan → ML pondera votos → probabilidad → Monte Carlo contrasta y propone tamaño
      → ¿pasa el riesgo? ── sí → orden a IBKR (con capital asignado) → diario y aviso (resultado neto)
                         └─ no → bloquea y explica por qué        → diario y aviso
      (el ML aprende de cada resultado neto)
```

Las 10 estrategias votan, el ML pondera cada voto según su historial y convierte la votación en una probabilidad, Monte Carlo la contrasta y propone el tamaño, y el riesgo tiene la última palabra. Cada decisión, se ejecute o no, termina en el diario con su resultado neto de costes, y de ahí aprende el ML. En modo semiautomático, antes de enviar la orden se pide tu aprobación desde la notificación; el kill-switch puede detener el flujo en cualquier punto.

## Catálogo inicial de estrategias

Empezamos con 3 estrategias de familias distintas (marcadas con ★) y ampliamos a 12 solo cuando las primeras pasen validación. Todas comparten la misma interfaz: reciben datos y devuelven una señal con dirección, fuerza y confianza.

| # | Estrategia | Familia | Horizonte | Mejor régimen |
| --- | --- | --- | --- | --- |
| 1 ★ | Seguimiento de tendencia (medias / canales) | Tendencia | Medio–largo | Tendencias claras |
| 2 ★ | Reversión a la media (RSI / bandas) | Reversión | Corto | Mercado lateral |
| 3 ★ | Momentum relativo entre activos | Momentum | Medio | Rotación sectorial |
| 4 | Ruptura de rango con volumen | Ruptura | Corto–medio | Salida de consolidación |
| 5 | Ruptura de volatilidad (compresión) | Volatilidad | Corto | Antes de expansiones |
| 6 | Pares / spread estadístico | Relativo | Corto–medio | Correlaciones estables |
| 7 | Momentum de series temporales | Momentum | Largo | Tendencias macro |
| 8 | Reacción a resultados empresariales | Eventos | Corto | Temporada de resultados |
| 9 | Pánico y rebote (VIX / miedo extremo) | Sentimiento | Corto | Picos de miedo |
| 10 | Volatilidad objetivo (risk parity) | Asignación | Largo | Cualquiera |
| 11 | Estacionalidad (calendario) | Estadística | Corto | Patrones de calendario |
| 12 | Filtro de régimen (risk-on / risk-off) | Meta-estrategia | Medio | Cambios de régimen |

La número 12 no opera sola: decide qué estrategias tienen más peso según el estado del mercado. Las tres primeras se eligieron porque se complementan: cada una gana en un tipo de mercado distinto.

## Validación y anti-sobreajuste

Una estrategia solo pasa a operar si supera los cinco filtros. El motivo: cuantas más variantes se prueban, más fácil es que alguna parezca buena por pura suerte.

**Backtest point-in-time (como si fuera hoy):** el motor de simulación avanza vela a vela. En cada momento, estrategias, ML, Monte Carlo y riesgo solo pueden leer datos con fecha anterior; un dato del futuro provoca un error, no un resultado. Las órdenes se ejecutan en la vela siguiente, con comisiones, spread y slippage reales de cada mercado.

**Walk-forward analysis:** incluido como filtro obligatorio (punto 2). Se repite de forma periódica para reentrenar el modelo de ML con datos nuevos.

1. **Datos separados por fechas:** entrenamiento, validación y un tramo final fuera de muestra que no se toca hasta el final, con parámetros congelados.
2. **Walk-forward con purga:** ventanas que avanzan en el tiempo, con huecos entre entrenamiento y prueba para que no se filtre información.
3. **CPCV (validación cruzada combinatoria con purga):** muchas combinaciones de tramos para estimar la probabilidad de sobreajuste.
4. **Sharpe deflactado:** corrige el Sharpe según cuántas variantes se han probado. Cada prueba queda contada en un registro.
5. **Robustez:** pequeños cambios de parámetros no deben hundir el resultado (buscamos mesetas, no picos), y Monte Carlo remezcla las operaciones para ver el rango de drawdowns posibles.

**Métricas que se miden siempre, netas de costes:** Sharpe, Sortino, drawdown máximo, Profit Factor, expectancy por operación, número de operaciones y exposición.

**Sesgos que se vigilan:** mirar al futuro (look-ahead), supervivencia (solo empresas que siguen existiendo), sobreajuste y costes irreales. La IA también puede "recordar" el pasado por su entrenamiento, así que sus propuestas se validan en datos posteriores a su fecha de corte.

## Interfaz de escritorio

App nativa para Mac y Windows hecha con Tauri y React, con notificaciones del sistema y un icono en la barra de menú (Mac) o en la bandeja (Windows). Se construye en la fase final, cuando el motor ya esté probado.

| Pantalla | Qué muestra | Qué puedes hacer |
| --- | --- | --- |
| Panel principal | Valor de la cuenta, P&L del día y total, drawdown actual frente al límite, régimen de mercado y medidor de miedo | Ver el estado de un vistazo |
| Posiciones y órdenes | Posiciones abiertas, órdenes pendientes, stops | Cerrar una posición a mano |
| Estrategias | Cada estrategia con su rendimiento, peso actual y estado (activa, en pausa, en validación) | Activar, pausar o ajustar pesos |
| Diario de decisiones | Cada decisión con su motivo: por qué entró, redujo o se quedó fuera, y el veredicto de riesgo | Buscar y filtrar el historial |
| Noticias y eventos | Eventos detectados con impacto, urgencia y efecto en el riesgo | Ver qué está moviendo al sistema |
| Laboratorio IA | Propuestas de la IA y su resultado en validación | Aprobar o rechazar cambios |
| Backtests | Resultados, curvas, Monte Carlo y estrés | Lanzar y comparar pruebas |
| Ajustes | Broker y claves, límites de riesgo, modo de operación, notificaciones | Configurar el sistema |

**Modos de operación**, siempre visibles en la parte superior:

- **Simulación:** paper trading con precios reales y dinero ficticio.
- **Semiautomático:** el sistema propone cada operación y tú la apruebas desde la notificación.
- **Automático:** opera solo dentro de los límites de riesgo.
- **Botón de parada (kill-switch):** siempre visible; cierra o congela todo con un clic.

**Capital asignado ajustable:** desde la fase de prueba, un control en el panel principal fija con cuánto dinero opera el sistema (en total y por mercado). El riesgo calcula todos los tamaños sobre esa cantidad, nunca sobre el saldo completo de la cuenta. Cada cambio queda registrado.

**Notificaciones nativas:** entradas y salidas, límite de riesgo cerca o alcanzado, evento de mercado importante, propuesta de la IA lista para revisar y cualquier fallo de conexión. Cada una explica el motivo en una línea.

**Comportamiento:** el motor corre en la nube 24/7 y sigue operando aunque apagues el ordenador; la app se conecta a él de forma segura y muestra las notificaciones mientras esté abierta o en la bandeja. Para distribuirla hay que firmarla digitalmente (Apple Developer en Mac, certificado de firma de código en Windows); para tus pruebas no hace falta.

## Stack tecnológico y estructura de carpetas

Todo el motor en Python; la app en Tauri + React. Usamos motores probados para la fontanería y programamos nosotros lo que es la ventaja del producto.

| Pieza | Tecnología | Por qué |
| --- | --- | --- |
| Lenguaje del motor | Python 3.12+ con tipado estricto | Estándar en quant, mejor ecosistema y donde la IA programa más fiable |
| Datos | Polars, DuckDB, Parquet | Rápido, local y sin servidor de base de datos |
| Exploración rápida | vectorbt | Prueba miles de variantes en segundos |
| Simulación y ejecución | NautilusTrader (núcleo en Rust) | Mismo código en backtest y en real; funciona en Mac y Windows |
| Broker | Interactive Brokers (principal) + Kraken opcional para cripto | Una cuenta para acciones, ETF, índices (vía ETF, futuros o CFD), forex y 11 criptos, con cuenta paper; NautilusTrader tiene adaptador para ambos |
| API local | FastAPI | Conecta motor e interfaz |
| App de escritorio | Tauri + React | Ligera, nativa en Mac y Windows, notificaciones del sistema |
| Calidad | pytest, mypy, ruff | Pruebas automáticas y código limpio |

```text
ai-trader/
├── core/              # contratos comunes entre módulos (tipos compartidos)
├── data/              # ingesta, limpieza, almacenamiento, splits por fecha
├── risk/              # risk_engine.py, costs.py, limits.py, kill_switch.py
├── strategies/        # base_strategy.py + una carpeta por familia
├── portfolio/         # combinación de señales, Monte Carlo, regímenes
├── events/            # noticias, VIX, sentimiento, calendario de resultados
├── validation/        # walk-forward, CPCV, Sharpe deflactado, registro de pruebas
├── backtest_and_sim/  # adaptadores de NautilusTrader, estrés, paper trading
├── execution/         # conexión con el broker y reconciliación
├── engine_ai/         # investigación con IA y propuestas
├── product_api/       # API local para la app
├── app/               # app de escritorio (Tauri + React)
├── config/            # parámetros y límites (sin claves dentro)
├── tests/             # pruebas de cada módulo
└── docs/              # decisiones y documentación
```

Las claves del broker nunca van en el código: se guardan en el llavero del sistema (Keychain en Mac, Credential Manager en Windows).

**Despliegue final en la nube:** el motor completo corre en un servidor en la nube 24/7 y usa Claude por API (Haiku para noticias y tareas simples, Sonnet u Opus para el laboratorio). Durante el desarrollo puede correr en local. Las claves del broker y de la API se guardan en un gestor de secretos del servidor.

## Hoja de ruta por fases

Siete fases en orden. Cada una tiene una condición de paso: no se avanza hasta cumplirla.

1. **Cimientos:** estructura del proyecto, motor de riesgo, plantilla de estrategias, datos point-in-time de todos los mercados y sistema de validación con walk-forward.
   - Paso: pruebas automáticas del riesgo en verde y datos sin huecos ni sesgo de futuro.
2. **Primeras estrategias y votación:** las 3 primeras estrategias, el director con votación ponderada por ML y Monte Carlo, todo con costes reales.
   - Paso: al menos una estrategia supera los cinco filtros de validación.
3. **Eventos y miedo:** noticias, VIX, sentimiento y su efecto sobre el riesgo.
   - Paso: el módulo mejora el drawdown fuera de muestra sin empeorar el resultado neto.
4. **Entrenamiento: backtest y tiempo real a la vez.** El sistema sigue haciendo backtests mientras opera en tiempo real con IBKR (paper y, si lo decidís, una cantidad pequeña ajustable de dinero real). El ML aprende de los resultados.
   - Paso: 3 meses sin fallos críticos y resultados dentro de lo esperado.
5. **Ampliar a 10+ estrategias y laboratorio con Claude:** la votación completa de 10 estrategias; el laboratorio propone y la validación filtra.
   - Paso: cada estrategia nueva aporta diversificación real (baja correlación con las demás).
6. **Nube y app de escritorio:** motor desplegado en la nube 24/7 con Claude por API; app Tauri para Mac y Windows con notificaciones nativas.
   - Paso: el motor corre una semana en la nube sin intervención y la app se instala limpia en un ordenador nuevo.
7. **Escalar capital y, si se quiere, distribución a terceros.**
   - Paso: consulta legal antes de ofrecerlo a otras personas.

## Riesgos y límites honestos

El mayor riesgo no es técnico: es creer un backtest que no se repetirá en real.

| Riesgo | Qué puede pasar | Cómo lo mitigamos |
| --- | --- | --- |
| Sobreajuste | Estrategias que solo funcionaron en el pasado | Los cinco filtros de validación y el registro de todas las pruebas |
| IA que "recuerda" el pasado | La IA parece acertar porque ya conoce lo que pasó | Validar sus propuestas en datos posteriores a su fecha de corte |
| Costes subestimados | Beneficio en backtest, pérdida en real | Comisiones, spread y slippage pesimistas en cada prueba |
| Fallos operativos | Ordenador apagado, conexión caída, orden duplicada | Stops en el broker, reconciliación de posiciones, alertas y kill-switch |
| Eventos extremos | Gaps y caídas bruscas que saltan los stops | Pruebas de estrés, límites de exposición y de correlación |
| Velocidad en noticias | Los grandes reaccionan antes a los titulares | Usar las noticias para ajustar el riesgo, no para competir en velocidad |
| Legal | Ofrecerlo a terceros puede requerir autorización de la CNMV | Uso personal primero; consulta con abogado antes de distribuirlo |

Para que opere solo de forma fiable, el motor necesita estar encendido siempre: un PC que no se apague o un servidor en la nube.

**Dos riesgos propios de la votación y el ML:**

- **Votos que no son independientes:** si 3 estrategias de tendencia dicen lo mismo, cuentan casi como un solo voto. El ML tiene en cuenta la correlación entre estrategias para que 6 contra 4 no sea una falsa mayoría.
- **Aprender demasiado rápido:** si el ML cambia los pesos tras pocas operaciones, aprende ruido. Los pesos solo se reentrenan en el ciclo de walk-forward, con un mínimo de operaciones, y cada versión nueva pasa la validación antes de operar.

## Motor de IA

Decisión: el sistema final corre en la nube con Claude por API. Durante el desarrollo y las primeras pruebas se puede usar Ollama en local para no gastar. Hay dos tipos de IA con papeles distintos:

- **Machine learning (decide en cada operación):** un modelo rápido y reproducible que pondera los votos de las estrategias, calcula la probabilidad y aprende de aciertos y errores con resultados netos de costes. Corre dentro del motor, sin coste por uso.
- **Claude (analiza e investiga):** lee noticias y mide el miedo (Haiku), revisa el rendimiento de las estrategias, propone mejoras en el laboratorio (Sonnet u Opus) y explica las decisiones en lenguaje claro.
- **Por qué no decide Claude cada operación:** sería más lento, más caro y no daría siempre la misma respuesta ante los mismos datos, así que no se podría hacer un backtest fiable.
- **Coste:** se paga la API de Anthropic aparte de la suscripción Pro (unos 15–25 $ al mes en uso normal), con límite de gasto en la consola.
- **Seguridad:** si Claude falla, el sistema sigue operando con el ML y sus reglas, el módulo de eventos pasa a neutral y la app avisa.

## Decisiones pendientes

- [x] Mercado inicial: todos (acciones, ETF, índices y cripto).
- [x] Broker: Interactive Brokers.
- [x] Dónde corre el motor: en la nube con Claude.
- [ ] Capital orientativo y pérdida máxima aceptable (para fijar los límites de riesgo).
- [ ] Proveedor de la nube para el despliegue final.
- [ ] ¿Añadir Kraken para tener más criptomonedas que las 11 de IBKR?
