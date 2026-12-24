"""Un paquete ``anthropic`` falso (sin red) que apunta lo que se le pide y contesta lo que diga el test."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest


@dataclass
class FakeAnthropic:
    """``reply`` = bloques que devuelve; ``error`` = excepción que lanza. ``calls`` guarda cada petición."""

    text: str = ""
    stop_reason: str = "end_turn"
    error: Exception | None = None
    options: dict[str, Any] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)

    def create(self, **request: Any) -> SimpleNamespace:
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        # Como contesta Claude: primero un bloque con lo que ha pensado (vacío) y después el texto, si le quedó sitio.
        content = [SimpleNamespace(type="thinking", thinking="")]
        if self.text:
            content.append(SimpleNamespace(type="text", text=self.text))
        return SimpleNamespace(
            content=content,
            stop_reason=self.stop_reason,
            model=request["model"],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=500),
        )

    def install(self, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
        module = ModuleType("anthropic")

        class AnthropicError(Exception):
            pass

        class APIError(AnthropicError):
            pass

        def client(**options: Any) -> SimpleNamespace:
            self.options = options
            messages = SimpleNamespace(create=self.create)
            return SimpleNamespace(messages=messages, beta=SimpleNamespace(messages=messages))

        module.AnthropicError = AnthropicError  # type: ignore[attr-defined]
        module.APIError = APIError  # type: ignore[attr-defined]
        module.Anthropic = client  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "anthropic", module)
        return module
