"""The extension's wiring: what the bridge is told, how the body is served and stopped, and the
records it keeps through the Vessel's API. No Core, no Node, no game."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from mc_testkit import (
    FakeCtx,
    MinecraftConnector,
    ext_main,
    mc_bridge,
    mc_records,
    mc_settings,
)

from core.extensions.manifest import load_manifest

SOURCE = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mc_settings.settings, "values", {})


def test_manifest_is_valid_and_declares_the_framework() -> None:
    manifest = load_manifest(SOURCE / "synth-extension.toml")
    assert manifest.id == "official/minecraft"
    assert [r.name for r in manifest.requires.runtimes] == ["node"]
    assert (SOURCE / manifest.requires.runtimes[0].lockfile).is_file()
    assert [v.name for v in manifest.provides.vessels] == ["minecraft"]
    assert "MINECRAFT_SERVER_HOST" in {f.key for f in manifest.config}


def test_bridge_is_told_the_operators_settings_and_her_name() -> None:
    mc_settings.settings.values = {
        "MINECRAFT_SERVER_HOST": "10.0.0.2",
        "MINECRAFT_SERVER_PORT": 25565,
        "MINECRAFT_SERVER_VERSION": "1.21.4",
        "SYNTH_NAME": "Rekku",
    }
    told = ext_main.bridge_settings()
    assert told["MC_SERVER_HOST"] == "10.0.0.2"
    assert told["MC_SERVER_PORT"] == "25565"
    assert told["MC_VERSION"] == "1.21.4"
    assert told["MC_BOT_USERNAME"] == "Rekku"
    assert told["BRIDGE_HOST"] == "127.0.0.1" and told["BRIDGE_PORT"] == "8137"


def test_the_username_override_wins_and_nameless_falls_back() -> None:
    mc_settings.settings.values = {
        "MINECRAFT_BOT_USERNAME_OVERRIDE": "Bot",
        "SYNTH_NAME": "Rekku",
    }
    assert ext_main.bridge_settings()["MC_BOT_USERNAME"] == "Bot"
    mc_settings.settings.values = {}
    assert ext_main.bridge_settings()["MC_BOT_USERNAME"] == "Synth"


def test_the_bridge_environment_is_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DB_PASSWORD", "secret")
    bridge = mc_bridge.BridgeProcess(
        node=None,
        script=tmp_path / "minecraft_bridge.js",
        data_dir=tmp_path,
        settings=ext_main.bridge_settings,
        log=FakeCtx().log,
    )
    env = bridge.environment()
    assert "DB_PASSWORD" not in env
    assert env["MC_AUTH"] == "offline"


async def test_a_bridge_without_node_says_why(tmp_path: Path) -> None:
    bridge = mc_bridge.BridgeProcess(
        node=None,
        script=tmp_path / "minecraft_bridge.js",
        data_dir=tmp_path,
        settings=ext_main.bridge_settings,
        log=FakeCtx().log,
    )
    started = await bridge.start()
    assert started["ok"] is False and "Node.js" in started["detail"]


class _MainCtx(FakeCtx):
    """A ctx a whole ``main`` can run on."""

    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        self.stopping = asyncio.Event()
        self.served: list[tuple[str, Any]] = []
        outer = self

        class Vessels:
            def serve(self, name: str, connector: Any) -> None:
                outer.served.append((name, connector))

            async def describe_body(self, name: str, wanted: Any = None) -> dict:
                return {"name": "Rekku"}

            async def settings(self, name: str) -> dict:
                return {"VESSEL_SELF_PRESERVATION": True}

        class Config:
            async def all(self) -> dict:
                return {"MINECRAFT_SERVER_HOST": "10.0.0.2"}

        self.vessels = Vessels()  # type: ignore[assignment]
        self.config = Config()  # type: ignore[assignment]

    def runtime(self, name: str) -> Path | None:
        return None


async def test_main_serves_the_body_and_stops_cleanly(tmp_path: Path) -> None:
    ctx = _MainCtx(tmp_path)
    task = asyncio.ensure_future(ext_main.main(ctx))  # type: ignore[arg-type]
    for _ in range(100):
        if ctx.served:
            break
        await asyncio.sleep(0.01)
    assert ctx.served and ctx.served[0][0] == "minecraft"
    assert isinstance(ctx.served[0][1], MinecraftConnector)
    # the settings are read before she is served, and her name is the bot's
    assert mc_settings.settings.values["MINECRAFT_SERVER_HOST"] == "10.0.0.2"
    assert ext_main.bridge_settings()["MC_BOT_USERNAME"] == "Rekku"
    ctx.stopping.set()
    await asyncio.wait_for(task, 5)


# ---------------------------------------------------------------- the records through the API


async def test_records_are_scoped_to_the_server_she_is_on() -> None:
    ctx = FakeCtx()
    records = mc_records.Records(ctx, "minecraft")
    records.set_active_world("My World!")
    await records.get_active_goal()
    ((args, _kwargs),) = ctx.called("goals.active")
    assert args == ("minecraft", "my world!")


async def test_records_degrade_to_nothing_when_the_vessel_cannot_answer() -> None:
    ctx = FakeCtx()

    async def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("down")

    ctx.answers.update({"goals.active": boom, "bases.all": boom, "quests.active": boom})
    records = mc_records.Records(ctx)
    assert await records.get_active_goal() is None
    assert await records.list_bases() == []
    assert await records.get_active_quest() is None


async def test_updating_a_goal_is_one_operation_at_a_time() -> None:
    ctx = FakeCtx()
    records = mc_records.Records(ctx)
    await records.update_active_goal(note="halfway", status="done")
    done = [m for m, _a, _k in ctx.calls]
    assert done == ["goals.complete"]  # a finished goal takes its closing note with it
    ctx2 = FakeCtx()
    await mc_records.Records(ctx2).update_active_goal(steps=["a", "b"], current_step=1)
    assert [m for m, _a, _k in ctx2.calls] == ["goals.set_plan", "goals.set_step"]
