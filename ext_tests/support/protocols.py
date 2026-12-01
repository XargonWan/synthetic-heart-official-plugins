"""What the tests of a protocol extension share: an endpoint, the Core's side faked, and a mocked HTTP client."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from core.external_endpoints.adapters.base import (
    BaseProtocolAdapter,
    ChatResponse,
    ModelInfo,
)
from core.external_endpoints.models import EndpointProtocol, ExternalEndpoint


def endpoint(protocol: str, **kw: Any) -> ExternalEndpoint:
    base: dict[str, Any] = dict(
        id=1,
        name="ep",
        display_label="ep",
        protocol=EndpointProtocol(protocol),
        base_url="https://api.example.org/v1",
        api_key_enc=None,
        enabled=True,
        capabilities={},
        subsystem_map={},
        available_models=[],
        default_model="m1",
        probe_status="never",
        last_probe_at=None,
        extra_config={"timeout": 5},
    )
    base.update(kw)
    return ExternalEndpoint(**base)



class FakeHost:
    def __init__(self, builtin: set[str] | None = None) -> None:
        self.factories: dict[str, Callable[[Any, str], Any]] = {}
        self._builtin = builtin or {"openai", "custom"}
        self.base_calls: list[tuple[str, tuple[Any, ...]]] = []
        self.factories["openai"] = lambda ep, key: FakeBase(self, ep, key)

    def builtin(self, name: str) -> bool:
        return name in self._builtin

    def factory_of(self, name: str) -> Callable[[Any, str], Any] | None:
        return self.factories.get(name)

    def register(self, name: str, factory: Callable[[Any, str], Any]) -> None:
        self.factories[name] = factory

    def unregister(self, name: str) -> None:
        self.factories.pop(name, None)


class FakeBase(BaseProtocolAdapter):
    """The Core's base-protocol adapter: records what it was asked."""

    def __init__(self, host: FakeHost, ep: Any, key: str) -> None:
        self.host, self.ep, self.key = host, ep, key

    async def chat_completion(self, messages, model=None, stream=False, **kwargs):
        self.host.base_calls.append(("chat", (messages, model)))
        return ChatResponse(content="from the core", model=model or "")

    async def list_models(self) -> list[ModelInfo]:
        self.host.base_calls.append(("models", ()))
        return [ModelInfo(id="base", name="Base")]

    async def probe_capabilities(self, models=None):
        self.host.base_calls.append(("capabilities", ()))
        return {"cortex": True}

    async def health_check(self) -> bool:
        return True

    async def ping_test(self, model=None, timeout=15.0, models=None):
        self.host.base_calls.append(("ping", (model,)))
        return True, "pong"


REAL_CLIENT = httpx.AsyncClient


def mock_client(
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    """Route the extension's HTTP calls to ``handler`` and record the requests."""
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    real = REAL_CLIENT
    monkeypatch.setattr(
        module.httpx,
        "AsyncClient",
        lambda *a, **kw: real(
            transport=httpx.MockTransport(wrapped), timeout=kw.get("timeout")
        ),
    )
    return seen
