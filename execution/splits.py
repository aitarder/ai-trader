"""Reconocer un split comparando la posición del libro con la de IBKR (decisión #31).

IBKR ajusta solo la posición (cantidad × ratio, coste medio ÷ ratio) y cancela los stops. El libro propio seguía con la
cantidad de antes: descuadre, sistema detenido y posición sin stop hasta que lo mirase una persona.

Un split es lo único que cambia la cantidad **sin cambiar el coste total**: vender no mueve el coste medio, y comprar
sube el coste total. Por eso basta con mirar la posición, sin esperar a que ninguna fuente lo anuncie.
"""

from __future__ import annotations

import math

MIN_CHANGE = 0.03  # por debajo (un dividendo en acciones del 2 %) no se distingue de las comisiones
_BASE_TOLERANCE = 0.01
_COMMISSIONS = 2.0  # IBKR mete la comisión en el coste medio y el libro no
_SMALL = 10  # ratios corrientes: 2, 3, 3/2, 5/4... y, con uno de los dos a 1, cualquier entero (20, 1/50...)
_LARGEST = 1000
_CLEAR = 1.4  # desde aquí, un cambio de escala no se confunde con el movimiento de un día


def _common_ratios() -> tuple[float, ...]:
    small = {n / d for n in range(1, _SMALL + 1) for d in range(1, _SMALL + 1)}
    whole = {float(n) for n in range(1, _LARGEST + 1)}
    stock_dividends = {1 + p / 100 for p in (4, 5, 6, 8, 15, 20)}
    return tuple(sorted((small | whole | {1 / n for n in whole} | stock_dividends) - {1.0}))


_COMMON = _common_ratios()


def is_common(ratio: float) -> bool:
    """¿Es un ratio de split corriente (4, 3/2, 1/10, 1,05...)?"""
    return any(math.isclose(ratio, r, rel_tol=1e-3) for r in _COMMON)


def split_ratio(
    ledger_quantity: float,
    ledger_avg: float,
    broker_quantity: float,
    broker_avg: float,
    *,
    announced: float | None = None,
    tolerance: float = 1e-6,
) -> float | None:
    """Acciones nuevas por cada antigua si la diferencia es un split; ``None`` si no lo es. ``announced``: el ratio que
    ya dio otra fuente (hace falta si la cantidad no cambia: una acción en un 3x2, con la media en efectivo)."""
    values = (ledger_quantity, ledger_avg, broker_quantity, broker_avg)
    if not all(math.isfinite(v) and v != 0 for v in values) or min(ledger_avg, broker_avg) <= 0:
        return None
    if ledger_quantity * broker_quantity < 0:
        return None
    by_cost = ledger_avg / broker_avg
    allowed = _BASE_TOLERANCE + _COMMISSIONS / abs(ledger_quantity * ledger_avg)

    def fits(ratio: float) -> bool:
        """Cuadran el coste medio y la cantidad (IBKR paga en efectivo la fracción de acción que sobra)."""
        missing = abs(ledger_quantity * ratio) - abs(broker_quantity)
        return abs(by_cost / ratio - 1) <= allowed and -tolerance <= missing < 1

    if announced is not None and fits(announced):
        return announced
    by_quantity = broker_quantity / ledger_quantity
    if abs(broker_quantity - ledger_quantity) <= tolerance or abs(by_cost - 1) <= max(MIN_CHANGE, 2 * allowed):
        return None
    fitting = [r for r in _COMMON if fits(r)]
    exact = [r for r in fitting if abs(ledger_quantity * r - broker_quantity) <= tolerance]
    if fitting:
        return min(exact or fitting, key=lambda r: abs(by_cost / r - 1))
    return by_quantity if abs(by_cost / by_quantity - 1) <= allowed else None


def on_scale(price: float, last: float, ratio: float) -> float:
    """``price`` en la escala de ``last``. Alrededor de un split, la fuente de precios y la posición no cambian de
    escala a la vez: ``ratio`` es lo que hay que multiplicar si ``price`` va aún (o ya) en la otra.
    Con un ratio pequeño no se toca: un 5 % puede ser un día normal, y el error de no tocarlo es ese 5 %."""
    if min(price, last, ratio) <= 0 or abs(math.log(ratio)) < math.log(_CLEAR):
        return price
    return min((price, price * ratio), key=lambda p: abs(math.log(p / last)))
