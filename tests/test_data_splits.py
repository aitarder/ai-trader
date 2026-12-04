import itertools
from pathlib import Path

import pandas as pd
import pytest

from data.calendar import sessions
from data.splits import (
    UNLOCK_ENV,
    HoldoutLockedError,
    LockedHoldout,
    SplitSpec,
    dev_splits,
    walk_forward,
)

SESS = sessions("2010-01-01", "2023-12-31")
SPEC = SplitSpec(pd.Timestamp("2016-12-31"), pd.Timestamp("2020-12-31"),
                 embargo_days=5, label_horizon=5)


def test_dev_splits_purged_and_no_oos() -> None:
    f = dev_splits(SESS, SPEC)
    assert f.train.max() < f.test.min()
    gap = SESS[(f.train.max() < SESS) & (f.test.min() > SESS)]
    assert len(gap) == SPEC.gap
    assert f.test.max() <= SPEC.validation_end


def test_walk_forward_never_touches_oos_and_is_ordered() -> None:
    folds = list(walk_forward(SESS, SPEC, train_size=500, test_size=100))
    assert len(folds) > 3
    for f in folds:
        assert f.train.max() < f.test.min()
        assert f.test.max() <= SPEC.validation_end
        between = SESS[(f.train.max() < SESS) & (f.test.min() > SESS)]
        assert len(between) == SPEC.gap
    # tests consecutivos no se solapan
    for a, b in itertools.pairwise(folds):
        assert a.test.max() < b.test.min()


def test_rolling_window_size() -> None:
    folds = list(walk_forward(SESS, SPEC, train_size=300, test_size=60, expanding=False))
    assert all(len(f.train) == 300 for f in folds)


def test_holdout_locked_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(UNLOCK_ENV, raising=False)
    h = LockedHoldout(SPEC, tmp_path / "audit.jsonl")
    with pytest.raises(HoldoutLockedError):
        h.unlock(SESS, "quiero mirar", "engine_ai")


def test_holdout_unlock_is_audited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(UNLOCK_ENV, "1")
    h = LockedHoldout(SPEC, tmp_path / "audit.jsonl")
    oos = h.unlock(SESS, "validación final estrategia X v1", "sebas")
    assert oos.min() > SPEC.validation_end
    assert h.access_count() == 1
