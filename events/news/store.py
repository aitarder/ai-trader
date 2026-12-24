"""Almacén de noticias y de sus clasificaciones (SQLite, solo crece).

- ``received_at`` = hora en que la noticia LLEGÓ a nuestro sistema: es la única fecha 100 % point-in-time (la de
  publicación del proveedor puede ser anterior o estar mal puesta). ``None`` solo para noticias históricas importadas
  sin hora de llegada: ``NewsEventSource`` les suma un margen a la publicación.
- Una noticia se graba una vez (la primera ``received_at`` manda, aunque el proveedor la repita) y se clasifica UNA
  vez: ``save_classification`` rechaza una segunda clasificación del mismo ``news_id`` (nunca se reclasifica el
  pasado; un cambio de prompt o modelo solo se aplica a noticias que lleguen después).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS news (
    news_id TEXT NOT NULL, provider TEXT NOT NULL, published_at TEXT NOT NULL, received_at TEXT,
    headline TEXT NOT NULL, summary TEXT NOT NULL, symbols TEXT NOT NULL, url TEXT NOT NULL,
    PRIMARY KEY (provider, news_id)
);
CREATE TABLE IF NOT EXISTS news_classifications (
    provider TEXT NOT NULL, news_id TEXT NOT NULL, classified_at TEXT NOT NULL, model_id TEXT NOT NULL,
    prompt_version TEXT NOT NULL, input_text TEXT NOT NULL, raw_response TEXT NOT NULL, valid INTEGER NOT NULL,
    tickers TEXT NOT NULL, category TEXT NOT NULL, severity REAL NOT NULL, direction TEXT NOT NULL,
    is_scheduled INTEGER NOT NULL, novelty TEXT NOT NULL, confidence REAL NOT NULL,
    PRIMARY KEY (provider, news_id)
);
"""


def _require_utc(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(None):
        raise ValueError(f"{name} debe llevar zona horaria UTC")


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class NewsItem:
    """Una noticia tal como la da el proveedor (``received_at`` lo pone el almacén al grabarla)."""

    news_id: str
    provider: str
    published_at: datetime
    headline: str
    summary: str = ""
    symbols: tuple[str, ...] = ()
    url: str = ""

    def __post_init__(self) -> None:
        _require_utc("published_at", self.published_at)
        if not self.news_id or not self.provider or not self.headline.strip():
            raise ValueError("una noticia necesita news_id, provider y titular")


@dataclass(frozen=True, slots=True)
class NewsClassification:
    """Resultado guardado de clasificar una noticia. ``valid=False`` = la respuesta no pasó la validación (neutral)."""

    news_id: str
    provider: str
    classified_at: datetime
    model_id: str
    prompt_version: str
    input_text: str
    raw_response: str
    valid: bool
    tickers: tuple[str, ...] = ()
    category: str = "otro"
    severity: float = 0.0
    direction: str = "neutra"
    is_scheduled: bool = False
    novelty: str = "nueva"
    confidence: float = 0.0

    def __post_init__(self) -> None:
        _require_utc("classified_at", self.classified_at)
        for name in ("severity", "confidence"):
            if not 0.0 <= getattr(self, name) <= 1.0:
                raise ValueError(f"{name} debe estar entre 0 y 1")


@dataclass(frozen=True, slots=True)
class StoredNews:
    """Noticia con su hora de llegada y su clasificación (si la tiene)."""

    item: NewsItem
    received_at: datetime | None
    classification: NewsClassification | None


class NewsStore:
    """SQLite en ``path`` (o ``":memory:"``)."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def add(self, item: NewsItem, received_at: datetime | None) -> bool:
        """Graba la noticia. Devuelve False si ya estaba (se conserva la primera ``received_at``)."""
        if received_at is not None:
            _require_utc("received_at", received_at)
        with self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO news VALUES (?,?,?,?,?,?,?,?)",
                (
                    item.news_id,
                    item.provider,
                    _iso(item.published_at),
                    None if received_at is None else _iso(received_at),
                    item.headline,
                    item.summary,
                    json.dumps(list(item.symbols)),
                    item.url,
                ),
            )
        return cur.rowcount == 1

    def save_classification(self, c: NewsClassification) -> None:
        """Guarda la clasificación. ``ValueError`` si la noticia no existe o ya estaba clasificada."""
        with self._db:
            exists = self._db.execute(
                "SELECT 1 FROM news WHERE provider=? AND news_id=?", (c.provider, c.news_id)
            ).fetchone()
            if exists is None:
                raise ValueError(f"noticia desconocida: {c.provider}/{c.news_id}")
            try:
                self._db.execute(
                    "INSERT INTO news_classifications VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        c.provider,
                        c.news_id,
                        _iso(c.classified_at),
                        c.model_id,
                        c.prompt_version,
                        c.input_text,
                        c.raw_response,
                        int(c.valid),
                        json.dumps(list(c.tickers)),
                        c.category,
                        c.severity,
                        c.direction,
                        int(c.is_scheduled),
                        c.novelty,
                        c.confidence,
                    ),
                )
            except sqlite3.IntegrityError:
                raise ValueError(f"{c.provider}/{c.news_id} ya está clasificada: no se reclasifica") from None

    def unclassified(self, limit: int | None = None, *, since: datetime | None = None) -> list[NewsItem]:
        """Noticias sin clasificar, de la más antigua a la más reciente (por llegada).

        Con ``since`` (en vivo) solo las llegadas desde esa hora y al revés, la más reciente primero: si hay muchas y
        ``limit`` corta, las que se quedan para luego son las viejas."""
        sql = (
            "SELECT n.* FROM news n LEFT JOIN news_classifications c "
            "ON c.provider=n.provider AND c.news_id=n.news_id WHERE c.news_id IS NULL "
        )
        if since is None:
            sql += "ORDER BY COALESCE(n.received_at, n.published_at), n.news_id"
        else:
            sql += "AND COALESCE(n.received_at, n.published_at) >= ? ORDER BY n.published_at DESC, n.news_id"
        rows = self._db.execute(
            sql + ("" if limit is None else f" LIMIT {int(limit)}"), () if since is None else (_iso(since),)
        ).fetchall()
        return [self._item(r) for r in rows]

    def classified(self, *, since: datetime | None = None) -> list[StoredNews]:
        """Noticias CON clasificación. ``since``: solo las que llegaron, se publicaron o se clasificaron desde entonces
        (en vivo se consulta en cada vuelta y el almacén no para de crecer); el filtro exacto lo hace quien consulta."""
        recent = (
            ""
            if since is None
            else "WHERE c.classified_at >= :since OR COALESCE(n.received_at, n.published_at) >= :since "
        )
        rows = self._db.execute(
            "SELECT n.*, c.classified_at, c.model_id, c.prompt_version, c.input_text, c.raw_response, c.valid, "
            "c.tickers, c.category, c.severity, c.direction, c.is_scheduled, c.novelty, c.confidence "
            "FROM news n JOIN news_classifications c ON c.provider=n.provider AND c.news_id=n.news_id "
            f"{recent}ORDER BY n.provider, n.news_id",
            {} if since is None else {"since": _iso(since)},
        ).fetchall()
        out: list[StoredNews] = []
        for r in rows:
            cls = NewsClassification(
                news_id=r[0],
                provider=r[1],
                classified_at=datetime.fromisoformat(r[8]),
                model_id=r[9],
                prompt_version=r[10],
                input_text=r[11],
                raw_response=r[12],
                valid=bool(r[13]),
                tickers=tuple(json.loads(r[14])),
                category=r[15],
                severity=r[16],
                direction=r[17],
                is_scheduled=bool(r[18]),
                novelty=r[19],
                confidence=r[20],
            )
            received = None if r[3] is None else datetime.fromisoformat(r[3])
            out.append(StoredNews(self._item(r), received, cls))
        return out

    def count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM news").fetchone()[0])

    @staticmethod
    def _item(r: Sequence[object]) -> NewsItem:
        return NewsItem(
            news_id=str(r[0]),
            provider=str(r[1]),
            published_at=datetime.fromisoformat(str(r[2])),
            headline=str(r[4]),
            summary=str(r[5]),
            symbols=tuple(json.loads(str(r[6]))),
            url=str(r[7]),
        )
