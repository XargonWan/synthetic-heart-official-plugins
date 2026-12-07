"""The RetroXR extension as a real process: it starts in the sandbox, finds the SDK's exploration module,
and the Vessel's proxy of its connector reaches it."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from core.extensions.api import register_core_api
from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.launcher import Launcher
from core.extensions.manifest import load_manifest
from core.extensions.memory_ports import memory_ports
from core.extensions.sandbox import RuntimeLayout, SandboxPolicy
from core.extensions.supervisor import RestartPolicy, Supervisor
from core.extensions.vessels import attach_vessels, register_vessel_api
from tests.support.waiting import wait_until
from tests.test_extensions_runtime import Harness
from tests.test_extensions_vessels import FakeHost

SOURCE = Path(__file__).resolve().parent.parent
EXT_ID = "official/retroxr"


@pytest_asyncio.fixture
async def rig(tmp_path: Path) -> AsyncIterator[SimpleNamespace]:
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_core_api(gateway, ports)
    host = FakeHost()
    register_vessel_api(gateway, host)
    warnings: list[str] = []
    attach_vessels(gateway, host, warn=warnings.append)
    layout = RuntimeLayout(tmp_path / "extensions")
    launcher = Launcher(gateway, layout, SandboxPolicy(drop_privileges=False))
    supervisor = Supervisor(
        launcher,
        RestartPolicy(
            initial_delay=0.05,
            max_delay=0.1,
            max_failures=3,
            hello_timeout=10.0,
            stop_grace=1.0,
            term_wait=0.5,
        ),
    )
    harness = Harness(layout, gateway, grants, ports, launcher, supervisor)
    try:
        yield SimpleNamespace(harness=harness, host=host, warnings=warnings)
    finally:
        await supervisor.stop_all()
        await gateway.close_all()


@pytest.mark.asyncio
async def test_the_extension_starts_and_the_vessel_reaches_its_connector(
    rig: SimpleNamespace,
) -> None:
    h = rig.harness
    manifest = load_manifest(SOURCE / "synth-extension.toml")
    directory = h.layout.install_dir(EXT_ID)
    directory.mkdir(parents=True)
    for name in ("ext_main.py", "convert.py", "connector.py"):
        shutil.copy(SOURCE / name, directory / name)
    h.grants.grant(EXT_ID, *manifest.permissions.capabilities)
    h.supervisor.register(manifest)
    await h.supervisor.start(EXT_ID)
    await wait_until(lambda: h.supervisor.status()[EXT_ID]["state"] == "running", 15)
    await wait_until(lambda: "retroxr" in rig.host.connectors, 5)
    assert rig.warnings == []
    remote = rig.host.connectors["retroxr"]
    assert remote.remembers_chat is True
    # the Vessel asks, the connector answers: she is not in the room, so there is no world to describe,
    assert await remote.get_world_state() is None
    # and her body is described through the Vessel's own API, round trip through the process
    body = await remote.get_embodiment_assets(["walk"])
    assert body == {"skin": "riko", "animations": ["walk"]}
    # a closed rift: the Vessel's connect is refused with the reason it can show
    assert await remote.connect({}, lambda event: None) is False
    assert "Summoner" in (remote.last_error or "")
    status = h.supervisor.status()[EXT_ID]
    assert status["state"] == "running" and status["restarts"] == 0
    await asyncio.sleep(0.2)
