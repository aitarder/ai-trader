"""Cliente de Claude para el laboratorio (S21) y control de gasto.

``ClaudeClient`` es la interfaz (en los tests, un objeto falso). ``AnthropicClient`` la cumple con el SDK oficial
``anthropic`` (extra ``[ai]``), modelo y esfuerzo de ``config/engine_ai``. Credenciales: ``ANTHROPIC_API_KEY`` en
``.env`` o en el entorno (o ``ant auth login``); nunca en el repo.

Proveedor (``provider`` en la config): ``anthropic`` (Claude por API, por defecto) o ``local``: cualquier servidor
compatible con la API de OpenAI (``/v1/chat/completions``), p. ej. **Ollama** (``http://localhost:11434/v1``),
LM Studio o llama.cpp. Con ``local`` no hace falta clave ni se gasta dinero (precio 0); ``LOCAL_LLM_API_KEY`` en
``.env`` solo si el servidor la pide. ``make_client(config)`` elige el cliente.

``SpendLedger`` lleva el gasto del mes en disco y corta antes de pasar ``monthly_budget_usd``: si la API falla o se
acaba el presupuesto, el laboratorio no hace nada y el motor sigue igual (ARQUITECTURA: "si Claude falla, el sistema
sigue operando"). Lo que gasta el motor (clasificar noticias e informes, ``EngineSpendMeter``) cuenta en el mismo
límite, pero va en su propio archivo (``engine_ai_spend.motor.json``): el motor y la app son dos programas y,
escribiendo los dos en el mismo, uno podría borrar lo que acaba de apuntar el otro.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from core.config import load_config
from core.files import write_text
from execution.settings import ROOT, read_dotenv

LOCAL_ANSWER_TOKENS = 4000  # respuesta corta de un modelo local
REQUEST_TIMEOUT_S = 300.0  # de fábrica el SDK espera 10 min por intento: demasiado para quien mira la pantalla


class LabUnavailableError(RuntimeError):
    """Claude no está disponible (sin clave, sin SDK, sin presupuesto, error de la API o negativa)."""


@dataclass(frozen=True, slots=True)
class ClaudeReply:
    text: str
    model: str
    input_tokens: int
    output_tokens: int


class ClaudeClient(Protocol):
    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply: ...


@dataclass(frozen=True, slots=True)
class LabConfig:
    """``config/engine_ai.example.yaml``."""

    enabled: bool = True
    provider: str = "anthropic"  # anthropic | local (servidor compatible con OpenAI: Ollama, LM Studio...)
    local_url: str = "http://localhost:11434/v1"
    local_model: str = "llama3.1"
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_tokens: int = 16000
    monthly_budget_usd: float = 20.0
    price_per_mtok: Mapping[str, tuple[float, float]] = field(default_factory=lambda: {"claude-opus-5-5": (4.0, 20.0)})
    spend_path: Path = Path("engine_state/engine_ai_spend.json")
    proposals_path: Path = Path("engine_state/lab/proposals.jsonl")

    def __post_init__(self) -> None:
        if self.provider not in ("anthropic", "local"):
            raise ValueError("engine_ai: provider debe ser anthropic o local")
        if self.provider == "local":
            return  # sin precio ni esfuerzo: el modelo local no cuesta dinero
        if self.effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ValueError("engine_ai: effort debe ser low, medium, high, xhigh o max")
        if self.max_tokens < 256 or not self.monthly_budget_usd >= 0:
            raise ValueError("engine_ai: max_tokens >= 256 y monthly_budget_usd >= 0")
        if self.model not in self.price_per_mtok:
            raise ValueError(f"engine_ai: falta el precio de {self.model} en price_per_mtok (para el límite de gasto)")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LabConfig:
        prices = {str(k): (float(v[0]), float(v[1])) for k, v in dict(data.get("price_per_mtok") or {}).items()}
        return cls(
            enabled=bool(data.get("enabled", True)),
            provider=str(data.get("provider", "anthropic")),
            local_url=str(data.get("local_url", "http://localhost:11434/v1")),
            local_model=str(data.get("local_model", "llama3.1")),
            model=str(data.get("model", "claude-opus-5-5")),
            effort=str(data.get("effort", "high")),
            max_tokens=int(data.get("max_tokens", 16000)),
            monthly_budget_usd=float(data.get("monthly_budget_usd", 20.0)),
            price_per_mtok=prices or {"claude-opus-5-5": (4.0, 20.0)},
            spend_path=Path(str(data.get("spend_path", "engine_state/engine_ai_spend.json"))),
            proposals_path=Path(str(data.get("proposals_path", "engine_state/lab/proposals.jsonl"))),
        )

    @classmethod
    def from_config(cls, root: Path = ROOT, env: Mapping[str, str] | None = None) -> LabConfig:
        """``config/engine_ai(.example).yaml``; ``AI_PROVIDER``, ``LOCAL_LLM_URL`` y ``LOCAL_LLM_MODEL`` del entorno o
        del ``.env`` mandan sobre el YAML (así quien descarga el proyecto elige el modelo sin tocar la config)."""
        data = dict(load_config("engine_ai"))
        merged: dict[str, str] = read_dotenv(root / ".env")
        merged.update(os.environ if env is None else env)
        for var, key in (
            ("AI_PROVIDER", "provider"),
            ("LOCAL_LLM_URL", "local_url"),
            ("LOCAL_LLM_MODEL", "local_model"),
        ):
            if merged.get(var):
                data[key] = merged[var].strip()
        return cls.from_dict(data)

    @property
    def active_model(self) -> str:
        return self.local_model if self.provider == "local" else self.model

    @property
    def answer_tokens(self) -> int:
        """Tope de una respuesta corta (chat, explicaciones). En Claude cuenta también lo que piensa antes de escribir:
        con 2000 o 4000 podía gastarlo todo pensando y no contestar nada. Solo se paga lo que se usa."""
        return LOCAL_ANSWER_TOKENS if self.provider == "local" else self.max_tokens

    def cost(self, reply: ClaudeReply) -> float:
        if self.provider == "local":
            return 0.0
        return self.api_cost(reply.model, reply.input_tokens, reply.output_tokens)

    def api_cost(self, model: str, input_tokens: int, output_tokens: int) -> float:
        """Dólares de una llamada a la API de Claude. La API puede contestar con el nombre del modelo y su fecha
        (``claude-haiku-5-5-20261001``). Uno sin precio se cuenta al más caro de la lista: mejor de más que de menos."""
        prices = self.price_per_mtok
        name = max((m for m in prices if model == m or model.startswith(f"{m}-")), key=len, default=None)
        price_in, price_out = prices[name] if name is not None else max(prices.values(), key=lambda p: p[1])
        return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


_SPEND_LOCK = threading.Lock()


def _read_months(path: Path) -> dict[str, float]:
    """Gasto guardado. Un archivo dañado (p. ej. por un apagón) no deja sin Claude a la app: se aparta y se empieza."""
    try:
        return {str(k): float(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
    except FileNotFoundError:
        return {}
    except (ValueError, TypeError, AttributeError):
        with contextlib.suppress(OSError):
            path.replace(path.with_name(path.name + ".danado"))
        return {}


@dataclass(slots=True)
class SpendLedger:
    """Gasto por mes (``AAAA-MM`` → dólares). Cada programa apunta en su JSON (``path``) y ``spent`` suma también el del
    otro (``other``)."""

    path: Path
    months: dict[str, float] = field(default_factory=dict)
    other: Path | None = None
    other_months: dict[str, float] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path, *, engine: bool = False) -> SpendLedger:
        """``path``: el de la config (``spend_path``), que es el de la app; ``engine``: apunta en el del motor."""
        motor = path.with_name(f"{path.stem}.motor{path.suffix}")
        own, other = (motor, path) if engine else (path, motor)
        return cls(own, _read_months(own), other, _read_months(other))

    def spent(self, now: datetime) -> float:
        key = f"{now:%Y-%m}"
        return self.months.get(key, 0.0) + self.other_months.get(key, 0.0)

    def reload(self) -> None:
        with _SPEND_LOCK:
            self.months = _read_months(self.path)
            self.other_months = _read_months(self.other) if self.other is not None else {}

    def add(self, now: datetime, usd: float) -> None:
        """Suma sobre lo que hay ahora en el disco: entre la pregunta y la respuesta (hasta minutos) otra ha podido
        apuntar su gasto, y escribir encima lo que se leyó al empezar lo borraba."""
        key = f"{now:%Y-%m}"
        with _SPEND_LOCK:
            self.months = _read_months(self.path)
            self.months[key] = self.months.get(key, 0.0) + usd
            write_text(self.path, json.dumps(self.months, indent=2))


class BudgetedClient:
    """Envuelve un ``ClaudeClient``: no llama si el mes ya llegó al presupuesto y apunta lo gastado."""

    def __init__(self, inner: ClaudeClient, config: LabConfig, ledger: SpendLedger, now: datetime) -> None:
        self._inner, self._config, self._ledger, self._now = inner, config, ledger, now

    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
        self._ledger.reload()
        if self._ledger.spent(self._now) >= self._config.monthly_budget_usd:
            raise LabUnavailableError(
                f"presupuesto del mes agotado ({self._ledger.spent(self._now):.2f} $ de "
                f"{self._config.monthly_budget_usd:.2f} $)"
            )
        reply = self._inner.complete(system, prompt, max_tokens=max_tokens)
        self._ledger.add(self._now, self._config.cost(reply))
        return reply


class EngineSpendMeter:
    """Límite mensual para lo que el motor le pide a Claude (cumple ``events.news.classifier.SpendMeter``)."""

    def __init__(self, config: LabConfig, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._config, self._clock = config, clock
        self._ledger = SpendLedger.load(config.spend_path, engine=True)

    def exhausted(self) -> str | None:
        """Motivo para no llamar, o ``None`` si queda presupuesto."""
        self._ledger.reload()
        spent, budget = self._ledger.spent(self._clock()), self._config.monthly_budget_usd
        return f"presupuesto del mes agotado ({spent:.2f} $ de {budget:.2f} $)" if spent >= budget else None

    def add(self, model: str, input_tokens: int, output_tokens: int) -> None:
        self._ledger.add(self._clock(), self._config.api_cost(model, input_tokens, output_tokens))


class AnthropicClient:
    """``ClaudeClient`` con el SDK oficial. Con negativa de seguridad (``stop_reason == "refusal"``), sin credenciales o
    sin sitio para contestar lanza ``LabUnavailableError``; los reintentos los hace el SDK."""

    def __init__(self, config: LabConfig, root: Path = ROOT) -> None:
        try:
            import anthropic  # type: ignore[import-not-found,unused-ignore]
        except ImportError as exc:  # pragma: no cover - depende del entorno
            raise LabUnavailableError('falta el SDK de Claude: pip install -e ".[ai]"') from exc
        key = os.environ.get("ANTHROPIC_API_KEY") or read_dotenv(root / ".env").get("ANTHROPIC_API_KEY")
        options = {"api_key": key} if key else {}
        self._client: Any = anthropic.Anthropic(timeout=REQUEST_TIMEOUT_S, **options)
        self._config = config

    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
        import anthropic  # type: ignore[import-not-found,unused-ignore]

        try:
            response = self._client.beta.messages.create(
                model=self._config.model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": self._config.effort},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AnthropicError as exc:
            raise LabUnavailableError(f"error de la API de Claude: {exc}") from exc
        except TypeError as exc:  # así avisa el SDK de que no hay ninguna credencial
            raise LabUnavailableError(f"falta ANTHROPIC_API_KEY en el .env ({exc})") from exc
        if response.stop_reason == "refusal":
            raise LabUnavailableError("Claude rechazó la petición")
        text = "".join(block.text for block in response.content if block.type == "text")
        if response.stop_reason == "max_tokens" and text.strip():
            text += "\n\n(Respuesta cortada: ha llegado al máximo de longitud.)"
        return ClaudeReply(text, response.model, response.usage.input_tokens, response.usage.output_tokens)


class LocalClient:
    """``ClaudeClient`` contra un modelo local con la API de OpenAI (``POST {local_url}/chat/completions``).

    Solo biblioteca estándar (sin dependencias). Errores de red o respuestas raras → ``LabUnavailableError``.
    """

    def __init__(self, config: LabConfig, root: Path = ROOT, timeout: float = 300.0) -> None:
        self._config = config
        self._timeout = timeout
        self._key = os.environ.get("LOCAL_LLM_API_KEY") or read_dotenv(root / ".env").get("LOCAL_LLM_API_KEY")

    def _url(self, path: str) -> str:
        return self._config.local_url.rstrip("/") + path

    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
        import urllib.request

        body = {
            "model": self._config.local_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "stream": False,
        }
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        request = urllib.request.Request(
            self._url("/chat/completions"), data=json.dumps(body).encode(), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310 - URL de la config
                data = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError, http.client.HTTPException) as exc:  # URLError y TimeoutError son OSError
            raise LabUnavailableError(f"el modelo local no responde en {self._config.local_url}: {exc}") from exc
        try:
            text = str(data["choices"][0]["message"]["content"] or "")
            usage = data.get("usage") or {}
            return ClaudeReply(
                text,
                str(data.get("model") or self._config.local_model),
                int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0),
            )
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LabUnavailableError(f"respuesta inesperada del modelo local: {exc}") from exc

    def reachable(self) -> bool:
        """¿Contesta el servidor? (``GET /models``, 2 s)."""
        import urllib.request

        try:
            with urllib.request.urlopen(self._url("/models"), timeout=2) as response:  # noqa: S310
                return bool(200 <= response.status < 300)
        except (OSError, ValueError, http.client.HTTPException):  # ValueError: dirección mal escrita
            return False


def make_client(config: LabConfig) -> ClaudeClient:
    """El cliente del proveedor configurado (``anthropic`` o ``local``)."""
    return LocalClient(config) if config.provider == "local" else AnthropicClient(config)
