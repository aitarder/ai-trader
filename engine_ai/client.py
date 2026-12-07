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
sigue operando").
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from core.config import load_config
from execution.settings import ROOT, read_dotenv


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

    def cost(self, reply: ClaudeReply) -> float:
        if self.provider == "local":
            return 0.0
        price_in, price_out = self.price_per_mtok.get(reply.model, self.price_per_mtok[self.model])
        return (reply.input_tokens * price_in + reply.output_tokens * price_out) / 1_000_000


@dataclass(slots=True)
class SpendLedger:
    """Gasto por mes (``AAAA-MM`` → dólares) en un JSON."""

    path: Path
    months: dict[str, float] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> SpendLedger:
        if not path.exists():
            return cls(path)
        return cls(path, {str(k): float(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()})

    def spent(self, now: datetime) -> float:
        return self.months.get(f"{now:%Y-%m}", 0.0)

    def add(self, now: datetime, usd: float) -> None:
        key = f"{now:%Y-%m}"
        self.months[key] = self.months.get(key, 0.0) + usd
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.months, indent=2), encoding="utf-8")


class BudgetedClient:
    """Envuelve un ``ClaudeClient``: no llama si el mes ya llegó al presupuesto y apunta lo gastado."""

    def __init__(self, inner: ClaudeClient, config: LabConfig, ledger: SpendLedger, now: datetime) -> None:
        self._inner, self._config, self._ledger, self._now = inner, config, ledger, now

    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
        if self._ledger.spent(self._now) >= self._config.monthly_budget_usd:
            raise LabUnavailableError(
                f"presupuesto del mes agotado ({self._ledger.spent(self._now):.2f} $ de "
                f"{self._config.monthly_budget_usd:.2f} $)"
            )
        reply = self._inner.complete(system, prompt, max_tokens=max_tokens)
        self._ledger.add(self._now, self._config.cost(reply))
        return reply


class AnthropicClient:
    """``ClaudeClient`` con el SDK oficial. Con negativa de seguridad (``stop_reason == "refusal"``) lanza
    ``LabUnavailableError``; los reintentos los hace el SDK."""

    def __init__(self, config: LabConfig, root: Path = ROOT) -> None:
        try:
            import anthropic  # type: ignore[import-not-found,unused-ignore]
        except ImportError as exc:  # pragma: no cover - depende del entorno
            raise LabUnavailableError('falta el SDK de Claude: pip install -e ".[ai]"') from exc
        key = os.environ.get("ANTHROPIC_API_KEY") or read_dotenv(root / ".env").get("ANTHROPIC_API_KEY")
        self._client: Any = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()
        self._config = config

    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:  # pragma: no cover - red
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
        except anthropic.APIError as exc:
            raise LabUnavailableError(f"error de la API de Claude: {exc}") from exc
        if response.stop_reason == "refusal":
            raise LabUnavailableError("Claude rechazó la petición")
        text = "".join(block.text for block in response.content if block.type == "text")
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
        import urllib.error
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
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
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
        except OSError:
            return False


def make_client(config: LabConfig) -> ClaudeClient:
    """El cliente del proveedor configurado (``anthropic`` o ``local``)."""
    return LocalClient(config) if config.provider == "local" else AnthropicClient(config)
