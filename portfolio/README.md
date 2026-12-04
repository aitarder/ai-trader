# `portfolio/`

**Dueño:** Sebastián · **Revisor:** Carlos · **Bloque:** S2 (ver `docs/TAREAS.md`)

El director: votación de estrategias + contraste con Monte Carlo. Entrega `TradeProposal` (o nada).

| Archivo | Qué hace |
| --- | --- |
| `director.py` | `VotingDirector(reader, costs, params=None)` cumple `core.interfaces.Director`. Reglas en su docstring |
| `voting.py` | Voto = signo × strength × confidence; grupos correlacionados pesan `n / (1 + (n−1)·ρ)` |
| `monte_carlo.py` | Bootstrap con semilla fija de retornos recientes, con stop (y gaps) y costes → probabilidad de beneficio |
| `stops.py` | Stop = 2 × ATR(14) / precio, entre 0,5 % y 30 % |
| `params.py` | Lee y valida `config/portfolio.example.yaml` |

v1 sin ML (fórmulas fijas). Los eventos se ignoran. Tipos: `core/contracts.py`. Tests: `tests/test_portfolio_director.py`.
