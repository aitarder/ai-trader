"""Códigos de bolsa: de los que usa IBKR a los nuestros (``Instrument.exchange``). Un único sitio (bloque C19).

IBKR llama a algunas bolsas con un código distinto al que usamos aquí (p. ej. Xetra es ``IBIS``). Para que un mismo
mercado no se guarde ni se configure con dos nombres, todo lo que llegue de IBKR (o escrito a mano con el código de
IBKR) se traduce con ``canonical_exchange``. Nuestros códigos son las claves de ``session_close`` en
``config/data.example.yaml`` y de ``costs.exchanges`` en ``config/risk_limits.example.yaml``.

Confirmados en la página de bolsas y códigos de IBKR y en guías de terceros (búsqueda web, 2026-12): Madrid ``BM``,
París ``SBF``, Milán ``BVME`` (y ``BVME.ETF`` para su segmento de ETF), Xetra ``IBIS`` (y ``IBIS2`` para su
segmento de ETF), Londres ``LSE`` (y ``LSEETF`` para su segmento de ETF). Los que ya coinciden con el nuestro
(``SBF``, ``BVME``, ``LSE``) no necesitan alias.
"""

from __future__ import annotations

# código de IBKR (en mayúsculas) -> nuestro código
IBKR_EXCHANGE_ALIASES: dict[str, str] = {
    "IBIS": "XETRA",
    "IBIS2": "XETRA",  # segmento de ETF de Xetra
    "BM": "BME",  # Bolsa de Madrid
    "BVME.ETF": "BVME",  # segmento de ETF de Borsa Italiana
    "LSEETF": "LSE",  # segmento de ETF de Londres
}


def canonical_exchange(code: str | None) -> str | None:
    """Nuestro código para ``code`` (sin espacios y sin distinguir mayúsculas si es un alias de IBKR).

    Un código que no es alias se devuelve tal cual (sin espacios), para no estropear los que ya son nuestros.
    ``None`` y la cadena vacía dan ``None``.
    """
    if code is None or not code.strip():
        return None
    clean = code.strip()
    return IBKR_EXCHANGE_ALIASES.get(clean.upper(), clean)
