"""Loads the Minecraft extension's modules for its tests, and stands in for the Core's API.

The extension's modules import each other by bare name (``import mc_settings``), as they do when
the Core runs it, so they are imported with the extension's folder on ``sys.path`` and removed from
``sys.modules`` afterwards (another extension may have a ``connector`` of its own). The modules
stay usable through the references they hold.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

SOURCE = Path(__file__).resolve().parent.parent
NAMES = (
    "mc_settings",
    "mc_records",
    "mc_quests",
    "mc_base_spec",
    "mc_target_names",
    "mc_bridge",
    "connector",
    "ext_main",
)


def load() -> dict[str, Any]:
    sys.path.insert(0, str(SOURCE))
    try:
        return {name: importlib.import_module(name) for name in NAMES}
    finally:
        sys.path.remove(str(SOURCE))
        for name in NAMES:
            sys.modules.pop(name, None)


MODULES = load()
connector = MODULES["connector"]
mc_settings = MODULES["mc_settings"]
mc_records = MODULES["mc_records"]
mc_quests = MODULES["mc_quests"]
mc_base_spec = MODULES["mc_base_spec"]
mc_target_names = MODULES["mc_target_names"]
mc_bridge = MODULES["mc_bridge"]
ext_main = MODULES["ext_main"]

MinecraftConnector = connector.MinecraftConnector
WorldState = connector.WorldState
VesselActionResult = connector.VesselActionResult
ENVIRONMENT = connector.ENVIRONMENT


class _Namespace:
    """An API namespace of the fake ctx: every call is recorded and answered from ``answers``."""

    def __init__(self, ctx: "FakeCtx", name: str) -> None:
        self._ctx = ctx
        self._name = name

    def __getattr__(self, method: str) -> Any:
        async def call(*args: Any, **kwargs: Any) -> Any:
            self._ctx.calls.append((f"{self._name}.{method}", args, kwargs))
            answer = self._ctx.answers.get(f"{self._name}.{method}")
            if callable(answer):
                result = answer(*args, **kwargs)
                if hasattr(result, "__await__"):
                    result = await result
                return result
            if answer is not None:
                return answer
            return self._ctx.defaults.get(method, {"status": "ok"})

        return call


class FakeCtx:
    """The Core's API as far as the connector uses it, without a Core."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.answers: dict[str, Any] = {}
        self.defaults: dict[str, Any] = {
            "active": None,
            "recent": [],
            "all": [],
            "nearest": None,
            "settings": {},
            "register": {"status": "ok"},
        }
        self.logs: list[tuple[str, str]] = []
        self.data_dir = data_dir or Path("/tmp/mc-ext-test")
        ctx = self

        class Log:
            def _w(self, level: str, message: str) -> None:
                ctx.logs.append((level, message))

            def debug(self, m: str) -> None:
                self._w("debug", m)

            def info(self, m: str) -> None:
                self._w("info", m)

            def warning(self, m: str) -> None:
                self._w("warning", m)

            def error(self, m: str) -> None:
                self._w("error", m)

        self.log = Log()
        self.goals = _Namespace(self, "goals")
        self.bases = _Namespace(self, "bases")
        self.quests = _Namespace(self, "quests")
        self.vessels = _Namespace(self, "vessels")
        self.config = _Namespace(self, "config")

    def called(self, method: str) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        return [(a, k) for m, a, k in self.calls if m == method]
