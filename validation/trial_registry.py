"""Registro de TODAS las pruebas (backtests) que se hacen al investigar una estrategia.

Para qué: el Sharpe deflactado (``validation.deflated_sharpe``) corrige el Sharpe de la mejor prueba según
**cuántas** se hicieron y **cuánto variaron** sus Sharpes. Si una prueba no se registra, el número de pruebas sale
bajo y el Sharpe deflactado sale optimista: por eso aquí se registra todo, también lo que salió mal.

Reglas:
- Archivo JSON Lines (una prueba por línea) que **solo crece**: nada se borra ni se reescribe. Una línea corrupta es
  un error, nunca se salta (saltarla contaría menos pruebas). La única excepción es la última si quedó a medias
  (apagón, o la app se actualizó con la validación en marcha): esa prueba no llegó a registrarse y se repite al
  relanzar. Antes, una línea cortada dejaba sin poder validar nada más hasta arreglar el archivo a mano.
- Sharpe, asimetría y curtosis se guardan **por periodo, sin anualizar** (curtosis no en exceso: normal = 3), que es
  como los usa el Sharpe deflactado. Pruebas con distinta frecuencia (``periods_per_year``, p. ej. 365 con un
  universo con cripto y 252 solo con acciones) no se comparan tal cual: ``stats(..., periods_per_year=x)`` pasa cada
  Sharpe por periodo a la frecuencia ``x`` (mismo Sharpe anualizado: ``SR · sqrt(ppy / x)``) y **cuentan todas** en
  el nº de pruebas (no se descarta ninguna: eso haría el Sharpe deflactado menos exigente). Sin ``periods_per_year``
  y con frecuencias mezcladas, ``stats`` da error.
- Huella (``fingerprint``) = estrategia + parámetros + ventana de datos + frecuencia + ``dataset`` (qué activos y qué
  velas). Repetir exactamente la misma prueba queda anotado, pero cuenta una sola vez: si no, las copias inflarían el
  nº de pruebas y, peor, encogerían la varianza de Sharpes (lo que haría el Sharpe deflactado **menos** exigente).
  Cuenta la primera aparición. Sin ``dataset``, validar lo mismo con otros activos (ETF y luego acciones) o con velas
  de 1 h pasaba por una repetición: no sumaba pruebas y se deflactaba con los Sharpes de los otros datos.
- Una prueba sin Sharpe definido (sin operaciones o retornos constantes) cuenta en el nº de pruebas (se intentó)
  pero no en la varianza de Sharpes.
- Si hay varias pruebas pero menos de 2 con Sharpe definido, la varianza de Sharpes no se puede estimar y
  ``stats`` da error: con varianza 0 el Sharpe deflactado no deflactaría nada (sería un PSR contra 0).
- Se relee el archivo en cada consulta: otro proceso (u otra instancia) puede haber añadido pruebas y contar con
  una copia vieja daría menos pruebas de las hechas.
- ``scope`` = ``strategy_id`` cuenta las variantes de esa estrategia; ``None`` cuenta todas (más exigente). El nº de
  pruebas es bruto: no se descuenta la correlación entre variantes parecidas (conservador).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from statistics import variance
from typing import Any

from validation.deflated_sharpe import deflated_sharpe_ratio, sample_skew_kurtosis
from validation.metrics import sharpe_ratio

_FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True)
class Trial:
    """Una prueba registrada. ``sharpe``/``skew``/``kurtosis`` son ``None`` si no están definidos."""

    trial_id: str
    recorded_at: datetime
    strategy_id: str
    params: Mapping[str, float]
    data_start: datetime
    data_end: datetime
    periods_per_year: float
    n_obs: int
    sharpe: float | None  # por periodo, sin anualizar
    skew: float | None
    kurtosis: float | None  # no en exceso (normal = 3)
    fingerprint: str
    notes: str = ""
    returns: tuple[float, ...] | None = field(default=None, repr=False)  # solo si se pidió guardarlos (para la PBO)
    dataset: str = ""  # activos y velas usados; vacío en los registros antiguos


@dataclass(frozen=True, slots=True)
class TrialStats:
    """Lo que necesita el Sharpe deflactado de un conjunto de pruebas."""

    n_trials: int  # pruebas distintas (por huella), con o sin Sharpe definido
    n_with_sharpe: int  # de ellas, cuántas tienen Sharpe definido
    sharpe_variance: float  # varianza muestral de sus Sharpes por periodo (0 si hay menos de 2)
    periods_per_year: float


def fingerprint(
    strategy_id: str,
    params: Mapping[str, float],
    data_start: datetime,
    data_end: datetime,
    periods_per_year: float,
    dataset: str = "",
) -> str:
    """Huella estable de una prueba (no depende del orden de los parámetros)."""
    payload: dict[str, Any] = {
        "strategy_id": strategy_id,
        "params": {k: float(v) for k, v in sorted(params.items())},
        "data_start": data_start.astimezone(UTC).isoformat(),
        "data_end": data_end.astimezone(UTC).isoformat(),
        "periods_per_year": float(periods_per_year),
    }
    if dataset:  # sin él, la huella es la de siempre
        payload["dataset"] = dataset
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class TrialRegistry:
    """Registro de pruebas en ``path`` (JSON Lines, solo se añade). Se crea al registrar la primera."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._load()  # valida el archivo al abrirlo (una línea corrupta es un error desde el principio)

    @property
    def path(self) -> Path:
        return self._path

    def record(
        self,
        strategy_id: str,
        params: Mapping[str, float],
        returns: Sequence[float],
        *,
        periods_per_year: float,
        data_start: datetime,
        data_end: datetime,
        notes: str = "",
        store_returns: bool = False,
        now: datetime | None = None,
        dataset: str = "",
    ) -> Trial:
        """Registra una prueba a partir de sus retornos por periodo **netos de costes** y la devuelve.

        Se registra siempre, aunque salga mal o no tenga operaciones. ``store_returns=True`` guarda también los
        retornos (hacen falta para calcular la PBO entre pruebas con ``returns_matrix``).
        """
        if not strategy_id:
            raise ValueError("strategy_id vacío")
        if not periods_per_year > 0 or not math.isfinite(periods_per_year):
            raise ValueError("periods_per_year debe ser un número positivo")
        for name, moment in (("data_start", data_start), ("data_end", data_end)):
            if moment.tzinfo is None:
                raise ValueError(f"{name} debe llevar zona horaria")
        if not data_start < data_end:
            raise ValueError("data_start debe ser anterior a data_end")
        clean_params: dict[str, float] = {}
        for key, value in params.items():
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                raise ValueError(f"el parámetro {key} debe ser un número finito")
            clean_params[str(key)] = float(value)
        values = [float(r) for r in returns]
        if not all(math.isfinite(r) for r in values):
            raise ValueError("los retornos deben ser finitos")
        sharpe = _finite_or_none(sharpe_ratio(values, 1.0)) if len(values) >= 2 else None
        skew = kurt = None
        if sharpe is not None:
            s, k = sample_skew_kurtosis(values)
            skew, kurt = _finite_or_none(s), _finite_or_none(k)
        recorded_at = (now or datetime.now(UTC)).astimezone(UTC)
        trial = Trial(
            trial_id=uuid.uuid4().hex,
            recorded_at=recorded_at,
            strategy_id=strategy_id,
            params=clean_params,
            data_start=data_start.astimezone(UTC),
            data_end=data_end.astimezone(UTC),
            periods_per_year=float(periods_per_year),
            n_obs=len(values),
            sharpe=sharpe,
            skew=skew,
            kurtosis=kurt,
            fingerprint=fingerprint(strategy_id, clean_params, data_start, data_end, periods_per_year, dataset),
            notes=notes,
            returns=tuple(values) if store_returns else None,
            dataset=dataset,
        )
        self._append(trial)
        return trial

    def trials(self, scope: str | None = None) -> tuple[Trial, ...]:
        """Todas las líneas registradas (también las repetidas), en orden de registro. Lee siempre el archivo."""
        return tuple(t for t in self._load() if scope is None or t.strategy_id == scope)

    def unique_trials(self, scope: str | None = None) -> tuple[Trial, ...]:
        """Una prueba por huella (la primera vez que se hizo)."""
        seen: set[str] = set()
        unique: list[Trial] = []
        for t in self.trials(scope):
            if t.fingerprint not in seen:
                seen.add(t.fingerprint)
                unique.append(t)
        return tuple(unique)

    def n_trials(self, scope: str | None = None) -> int:
        return len(self.unique_trials(scope))

    def stats(self, scope: str | None = None, *, periods_per_year: float | None = None) -> TrialStats:
        """Nº de pruebas y varianza de Sharpes para el Sharpe deflactado.

        ``periods_per_year`` = frecuencia de la prueba que se va a deflactar: los Sharpes de pruebas hechas con otra
        frecuencia se pasan a esta (mismo Sharpe anualizado) y todas cuentan. Sin ella, error si mezclan frecuencias.
        Error también si no hay pruebas.
        """
        unique = self.unique_trials(scope)
        if not unique:
            raise ValueError(f"no hay pruebas registradas{f' de {scope}' if scope else ''}")
        frequencies = {t.periods_per_year for t in unique}
        if periods_per_year is None:
            if len(frequencies) > 1:
                raise ValueError(
                    f"las pruebas mezclan frecuencias {sorted(frequencies)}: indica periods_per_year para compararlas"
                )
            target = frequencies.pop()
        else:
            if not periods_per_year > 0 or not math.isfinite(periods_per_year):
                raise ValueError("periods_per_year debe ser un número positivo")
            target = float(periods_per_year)
        sharpes = [t.sharpe * math.sqrt(t.periods_per_year / target) for t in unique if t.sharpe is not None]
        if len(unique) > 1 and len(sharpes) < 2:
            raise ValueError(
                f"{len(unique)} pruebas pero solo {len(sharpes)} con Sharpe definido: no se puede estimar la varianza "
                "de Sharpes y el Sharpe deflactado no deflactaría nada"
            )
        return TrialStats(
            n_trials=len(unique),
            n_with_sharpe=len(sharpes),
            sharpe_variance=variance(sharpes) if len(sharpes) >= 2 else 0.0,
            periods_per_year=target,
        )

    def deflated_sharpe(self, trial: Trial, *, all_strategies: bool = False) -> float:
        """Sharpe deflactado de ``trial`` frente a las pruebas de su estrategia (o de todas, más exigente).

        La prueba tiene que estar registrada aquí: así nadie puede deflactar contra un recuento que no la incluye.
        Devuelve ``nan`` si la prueba no tiene Sharpe definido.
        """
        if not any(t.trial_id == trial.trial_id for t in self.trials()):
            raise ValueError("la prueba no está en este registro: regístrala antes de deflactar su Sharpe")
        scope = None if all_strategies else trial.strategy_id
        if trial.sharpe is None or trial.skew is None or trial.kurtosis is None:
            return math.nan
        stats = self.stats(scope, periods_per_year=trial.periods_per_year)
        return deflated_sharpe_ratio(
            trial.sharpe, stats.n_trials, stats.sharpe_variance, trial.n_obs, trial.skew, trial.kurtosis
        )

    def returns_matrix(self, scope: str) -> tuple[tuple[Trial, ...], tuple[tuple[float, ...], ...]]:
        """Pruebas únicas de ``scope`` con retornos guardados, alineadas para la PBO (misma ventana y longitud).

        Error si alguna prueba única de ``scope`` no guardó sus retornos (la PBO sin ella sería optimista) o si no
        comparten ventana de datos, frecuencia y nº de observaciones.
        """
        unique = self.unique_trials(scope)
        if len(unique) < 2:
            raise ValueError("la PBO necesita al menos 2 pruebas")
        missing = [t.trial_id for t in unique if t.returns is None]
        if missing:
            raise ValueError(f"{len(missing)} pruebas de {scope} no guardaron sus retornos (store_returns=True)")
        keys = {(t.data_start, t.data_end, t.periods_per_year, t.n_obs, t.dataset) for t in unique}
        if len(keys) > 1:
            raise ValueError("las pruebas no comparten datos: ventana, frecuencia, nº de observaciones o activos")
        return unique, tuple(t.returns for t in unique if t.returns is not None)

    # --- persistencia ---

    def _append(self, trial: Trial) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(_to_json(trial), sort_keys=True, separators=(",", ":"), allow_nan=False)
        lead = ""
        if self._path.exists():
            data = self._path.read_bytes()
            tail = data[data.rfind(b"\n") + 1 :]
            if tail:  # el último registro se cortó: pegado a él, el nuevo también se perdería
                try:
                    json.loads(tail)
                    lead = "\n"  # estaba entero: solo le faltaba el salto de línea
                except ValueError:
                    os.truncate(self._path, len(data) - len(tail))
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(lead + line + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def _load(self) -> list[Trial]:
        if not self._path.exists():
            return []
        trials: list[Trial] = []
        with self._path.open(encoding="utf-8") as fh:
            for number, line in enumerate(fh, start=1):
                if not line.strip():
                    continue
                try:
                    raw = json.loads(line, parse_constant=_reject_constant)
                    if not isinstance(raw, dict):
                        raise TypeError("la línea no es un objeto JSON")
                    trials.append(_from_json(raw))
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    if not line.endswith("\n"):
                        break  # la última, a medias: ver el docstring del módulo
                    raise ValueError(f"{self._path}:{number}: línea de registro corrupta ({exc})") from exc
        return trials


def _reject_constant(token: str) -> float:
    raise ValueError(f"valor no finito {token} en el registro")


def _finite_or_none(value: float) -> float | None:
    return value if math.isfinite(value) else None


def _to_json(trial: Trial) -> dict[str, Any]:
    return {
        "version": _FORMAT_VERSION,
        "trial_id": trial.trial_id,
        "recorded_at": trial.recorded_at.isoformat(),
        "strategy_id": trial.strategy_id,
        "params": dict(trial.params),
        "data_start": trial.data_start.isoformat(),
        "data_end": trial.data_end.isoformat(),
        "periods_per_year": trial.periods_per_year,
        "n_obs": trial.n_obs,
        "sharpe": trial.sharpe,
        "skew": trial.skew,
        "kurtosis": trial.kurtosis,
        "fingerprint": trial.fingerprint,
        "notes": trial.notes,
        "returns": list(trial.returns) if trial.returns is not None else None,
        "dataset": trial.dataset,
    }


def _from_json(raw: dict[str, Any]) -> Trial:
    if raw.get("version") != _FORMAT_VERSION:
        raise ValueError(f"versión de formato desconocida {raw.get('version')!r}")
    returns = raw["returns"]

    def opt(key: str) -> float | None:
        value = raw[key]
        return None if value is None else float(value)

    def when(key: str) -> datetime:
        value = datetime.fromisoformat(raw[key])
        if value.tzinfo is None:
            raise ValueError(f"{key} sin zona horaria")
        return value

    return Trial(
        trial_id=str(raw["trial_id"]),
        recorded_at=when("recorded_at"),
        strategy_id=str(raw["strategy_id"]),
        params={str(k): float(v) for k, v in raw["params"].items()},
        data_start=when("data_start"),
        data_end=when("data_end"),
        periods_per_year=float(raw["periods_per_year"]),
        n_obs=int(raw["n_obs"]),
        sharpe=opt("sharpe"),
        skew=opt("skew"),
        kurtosis=opt("kurtosis"),
        fingerprint=str(raw["fingerprint"]),
        notes=str(raw["notes"]),
        returns=None if returns is None else tuple(float(r) for r in returns),
        dataset=str(raw.get("dataset", "")),
    )
