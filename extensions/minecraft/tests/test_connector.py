"""Tests for the Minecraft connector (mock HTTP, no real bridge, no Core)."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import pytest
from mc_testkit import (
    ENVIRONMENT,
    FakeCtx,
    MinecraftConnector,
    VesselActionResult,
    connector as connector_mod,
    ext_main,
    mc_settings,
)


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with no settings read (the defaults apply)."""
    monkeypatch.setattr(mc_settings.settings, "values", {})


def _setting(monkeypatch: pytest.MonkeyPatch, **values: Any) -> None:
    monkeypatch.setattr(mc_settings.settings, "values", dict(values))


def test_describe_capabilities() -> None:
    caps = MinecraftConnector(FakeCtx()).describe_capabilities()
    assert caps["movement"] is True
    assert caps["chat"] is True
    assert caps["local"] is True


def test_world_actions_use_exact_item_ids_and_expose_drop() -> None:
    actions = MinecraftConnector(FakeCtx()).get_world_actions()

    assert actions["drop"]["required_fields"] == ["item"]
    assert "count" in actions["drop"]["optional_fields"]
    craft_description = actions["craft"]["description"]
    assert "oak_planks" in craft_description
    assert "stick" in craft_description
    assert "wooden_pickaxe" in craft_description
    assert "sticks" not in craft_description


def test_resolve_base_url_from_settings() -> None:
    conn = MinecraftConnector(FakeCtx())
    url = conn._resolve_base_url({"bridge_host": "10.0.0.5", "bridge_port": 9000})
    assert url == "http://10.0.0.5:9000"


def test_resolve_base_url_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = MinecraftConnector(FakeCtx())
    url = conn._resolve_base_url({})
    assert url == "http://127.0.0.1:8137"


def test_resolve_server_target_from_override() -> None:
    target = MinecraftConnector._resolve_server_target(
        {"host": "play.example.com", "port": "25565"}
    )
    assert target == {"host": "play.example.com", "port": 25565}


def test_resolve_server_target_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    target = MinecraftConnector._resolve_server_target({})
    assert target == {"host": "127.0.0.1", "port": 44383}


def test_resolve_server_target_remaps_loopback_in_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A loopback host is auto-remapped to the Docker host gateway in a container."""
    monkeypatch.setattr(
        connector_mod,
        "_is_in_container",
        lambda: True,
    )
    for loopback in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        target = MinecraftConnector._resolve_server_target(
            {"host": loopback, "port": 25565}
        )
        assert target == {"host": "host.docker.internal", "port": 25565}


def test_resolve_server_target_no_remap_on_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outside a container the loopback host is preserved as-is."""
    monkeypatch.setattr(
        connector_mod,
        "_is_in_container",
        lambda: False,
    )
    target = MinecraftConnector._resolve_server_target(
        {"host": "127.0.0.1", "port": 25565}
    )
    assert target == {"host": "127.0.0.1", "port": 25565}


def test_resolve_server_target_no_remap_for_non_loopback_in_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real LAN/remote host is never remapped, even inside a container."""
    monkeypatch.setattr(
        connector_mod,
        "_is_in_container",
        lambda: True,
    )
    target = MinecraftConnector._resolve_server_target(
        {"host": "192.168.1.13", "port": 44383}
    )
    assert target == {"host": "192.168.1.13", "port": 44383}


def test_resolve_server_target_no_version_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no configured version, the target omits the key (auto-detect)."""

    target = MinecraftConnector._resolve_server_target({})
    assert "version" not in target


def test_resolve_server_target_version_from_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A per-connect version override pins the protocol version in the target."""

    target = MinecraftConnector._resolve_server_target(
        {"host": "play.example.com", "port": 25565, "version": "1.21.4"}
    )
    assert target == {"host": "play.example.com", "port": 25565, "version": "1.21.4"}


def test_resolve_server_target_version_from_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The configured MINECRAFT_SERVER_VERSION is applied when no override is set."""

    _setting(monkeypatch, MINECRAFT_SERVER_VERSION="1.20.6")
    target = MinecraftConnector._resolve_server_target({})
    assert target["version"] == "1.20.6"


async def test_dispatch_event_hands_the_vessel_an_event() -> None:
    conn = MinecraftConnector(FakeCtx())
    received: List[Dict[str, Any]] = []

    async def emit(event: Dict[str, Any]) -> bool:
        received.append(event)
        return True

    conn._on_event = emit
    await conn._dispatch_event(
        {
            "event_type": "chat",
            "summary": "Steve: hi",
            "actor": "Steve",
            "salience": 0.7,
            "data": {"message": "hi"},
        }
    )
    assert len(received) == 1
    ev = received[0]
    assert ev["environment"] == ENVIRONMENT
    assert ev["event_type"] == "chat"
    assert ev["actor"] == "Steve"
    assert ev["data"] == {"message": "hi"}


async def test_dispatch_event_without_callback_is_noop() -> None:
    conn = MinecraftConnector(FakeCtx())
    conn._on_event = None
    # Should not raise.
    await conn._dispatch_event({"event_type": "chat", "summary": "x"})


async def test_dispatch_event_ignores_non_dict() -> None:
    conn = MinecraftConnector(FakeCtx())
    received: List[Dict[str, Any]] = []

    async def emit(event: Dict[str, Any]) -> bool:
        received.append(event)
        return True

    conn._on_event = emit
    await conn._dispatch_event("not a dict")  # type: ignore[arg-type]
    assert received == []


@pytest.mark.asyncio
async def test_act_when_not_connected_returns_error() -> None:
    conn = MinecraftConnector(FakeCtx())
    res = await conn.act("say", {"text": "hi"})
    assert isinstance(res, VesselActionResult)
    assert res.ok is False
    assert "not connected" in (res.detail or "")


@pytest.mark.asyncio
async def test_get_world_state_when_not_connected_returns_none() -> None:
    conn = MinecraftConnector(FakeCtx())
    assert await conn.get_world_state() is None


@pytest.mark.asyncio
async def test_act_posts_cmd_when_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = MinecraftConnector(FakeCtx())
    conn._connected = True
    captured: Dict[str, Any] = {}

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        captured["path"] = path
        captured["payload"] = payload
        return {"ok": True, "detail": "done", "data": {"x": 1}}

    monkeypatch.setattr(conn, "_post", _fake_post)
    res = await conn.act("move", {"x": 10})
    assert captured["path"] == "/cmd"
    assert captured["payload"] == {"action": "move", "payload": {"x": 10}}
    assert res.ok is True
    assert res.detail == "done"
    assert res.data == {"x": 1}


def test_cmd_http_timeout_explicit_budget() -> None:
    """An explicit ``timeout_ms`` outlives the bridge's own work budget."""
    conn = MinecraftConnector(FakeCtx())
    # collect_block with a 60 s bridge budget -> 70 s HTTP read.
    assert conn._cmd_http_timeout("collect_block", {"timeout_ms": 60000}) == 70.0
    # Max collect_block budget (300 s) stays under the HTTP cap.
    assert conn._cmd_http_timeout("collect_block", {"timeout_ms": 300000}) == 310.0
    # Absurd budgets are capped so a hung bridge cannot pin the Fast Lane.
    assert conn._cmd_http_timeout("collect_block", {"timeout_ms": 999999999}) == 315.0
    # Non-numeric payload is treated as absent.
    assert conn._cmd_http_timeout("collect_block", {"timeout_ms": "abc"}) == 130.0


def test_cmd_http_timeout_long_verbs_fallback() -> None:
    """Long-running verbs without an explicit budget still get headroom."""
    conn = MinecraftConnector(FakeCtx())
    assert conn._cmd_http_timeout("collect_block", {}) == 130.0
    assert conn._cmd_http_timeout("goto", {}) == 130.0
    assert conn._cmd_http_timeout("build_base", {}) == 130.0


def test_cmd_http_timeout_quick_verb_uses_default() -> None:
    """Quick verbs return None so the session default (10 s) applies."""
    conn = MinecraftConnector(FakeCtx())
    assert conn._cmd_http_timeout("say", {"text": "hi"}) is None
    assert conn._cmd_http_timeout("status", {}) is None


@pytest.mark.asyncio
async def test_act_passes_long_timeout_for_collect_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deliberate long-running verb must not report a spurious timeout."""
    conn = MinecraftConnector(FakeCtx())
    conn._connected = True
    captured: Dict[str, Any] = {}

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        captured["path"] = path
        captured["payload"] = payload
        captured["timeout"] = timeout
        return {"ok": True, "detail": "collected", "data": {"collected": 4}}

    monkeypatch.setattr(conn, "_post", _fake_post)
    res = await conn.act("collect_block", {"name": "oak_log", "count": 4})
    assert captured["timeout"] == 130.0
    assert res.ok is True


@pytest.mark.asyncio
async def test_poll_loop_detects_dead_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dead bridge must flip ``is_connected`` False.

    Regression test: ``_get`` swallows connection errors into
    ``{"ok": False, ...}`` (it never raises) and the bridge's success response
    has no ``ok`` key — so the poll loop must treat a response without the
    ``events`` key as a FAILED poll. Before the fix the failure counter was
    reset every tick, a dead bridge was never detected, and the vessel silently
    froze against a dead world (``is_connected`` stuck True, no reconnect).
    """
    conn = MinecraftConnector(FakeCtx())
    conn._connected = True
    monkeypatch.setattr(connector_mod, "_POLL_INTERVAL_SEC", 0.01)

    async def _fake_get(path: str) -> Dict[str, Any]:
        if path == "/events":
            return {"ok": False, "detail": "connection refused"}
        return {"ok": True, "connected": True}

    monkeypatch.setattr(conn, "_get", _fake_get)
    monkeypatch.setattr(conn, "_dispatch_event", AsyncMock())

    task = asyncio.create_task(conn._poll_loop())
    try:
        for _ in range(500):
            if not conn._connected:
                break
            await asyncio.sleep(0.01)
    finally:
        # The loop catches CancelledError internally and exits cleanly.
        task.cancel()
        await task

    assert conn._connected is False
    assert "lost contact" in (conn.last_error or "")


def _mock_skin_config(monkeypatch: pytest.MonkeyPatch, values: Dict[str, Any]) -> None:
    _setting(monkeypatch, **values)


@pytest.mark.asyncio
async def test_apply_skin_url_builds_command_from_the_template(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = MinecraftConnector(FakeCtx())
    captured: Dict[str, Any] = {}

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        captured["path"] = path
        captured["payload"] = payload
        return {"ok": True, "detail": "skin command sent", "data": {}}

    _mock_skin_config(
        monkeypatch,
        {
            "MINECRAFT_SKIN_URL": "https://synth.local/skin.png",
            "MINECRAFT_SKIN_MODEL": "slim",
            "MINECRAFT_SKIN_COMMAND_TEMPLATES": "/skin url {url} {model}",
        },
    )
    monkeypatch.setattr(conn, "_post", _fake_post)
    await conn._apply_skin()
    assert captured["path"] == "/cmd"
    assert captured["payload"]["action"] == "skin"
    assert (
        captured["payload"]["payload"]["command"]
        == "/skin url https://synth.local/skin.png slim"
    )


@pytest.mark.asyncio
async def test_apply_skin_url_default_tries_all_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no template override, both built-in provider syntaxes are tried at
    spawn (SkinRestorer mod + SkinsRestorer plugin)."""
    conn = MinecraftConnector(FakeCtx())
    commands: list[str] = []

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        commands.append(payload["payload"]["command"])
        return {"ok": True, "detail": "skin command sent", "data": {}}

    _mock_skin_config(
        monkeypatch,
        {
            "MINECRAFT_SKIN_URL": "https://example.com/skin.png",
            "MINECRAFT_SKIN_MODEL": "slim",
        },
    )
    monkeypatch.setattr(conn, "_post", _fake_post)
    await conn._apply_skin()
    url = "https://example.com/skin.png"
    assert commands == [
        f'/skin set web slim "{url}"',
        f"/skin url {url}",
    ]


@pytest.mark.asyncio
async def test_apply_skin_templates_list_overrides_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A newline-separated MINECRAFT_SKIN_COMMAND_TEMPLATES list is honoured
    verbatim (order preserved, blanks/dupes dropped)."""
    conn = MinecraftConnector(FakeCtx())
    commands: list[str] = []

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        commands.append(payload["payload"]["command"])
        return {"ok": True, "detail": "skin command sent", "data": {}}

    _mock_skin_config(
        monkeypatch,
        {
            "MINECRAFT_SKIN_URL": "https://host/skin.png",
            "MINECRAFT_SKIN_MODEL": "classic",
            "MINECRAFT_SKIN_COMMAND_TEMPLATES": (
                '/skin set web {model} "{url}"\n\n/skin url {url}\n'
            ),
        },
    )
    monkeypatch.setattr(conn, "_post", _fake_post)
    await conn._apply_skin()
    url = "https://host/skin.png"
    assert commands == [
        f'/skin set web classic "{url}"',
        f"/skin url {url}",
    ]


@pytest.mark.asyncio
async def test_apply_skin_no_url_is_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = MinecraftConnector(FakeCtx())
    called = False

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        nonlocal called
        called = True
        return {"ok": True}

    _mock_skin_config(monkeypatch, {"MINECRAFT_SKIN_URL": ""})
    monkeypatch.setattr(conn, "_post", _fake_post)
    await conn._apply_skin()
    assert called is False


@pytest.mark.asyncio
async def test_get_world_state_when_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = MinecraftConnector(FakeCtx())
    conn._connected = True

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        return {
            "ok": True,
            "data": {
                "health": 18.0,
                "position": {"x": 1, "y": 2, "z": 3},
                "connected": True,
                "username": "Synth",
            },
        }

    monkeypatch.setattr(conn, "_post", _fake_post)
    state = await conn.get_world_state()
    assert isinstance(state, dict)
    assert state["environment"] == ENVIRONMENT
    assert state["health"] == 18.0
    assert state["flags"]["connected"] is True
    assert state["extra"]["username"] == "Synth"
    assert "respawn" in state["possible_actions"]


# ---------------------------------------------------------------------------
# Connection-failure reason propagation (so Synth can tell the requester WHY).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connect_records_last_error_on_bridge_connect_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = MinecraftConnector(FakeCtx())

    async def _fake_reachable() -> bool:
        return True

    monkeypatch.setattr(conn, "server_reachable", _fake_reachable)

    async def _fake_ensure() -> None:
        return None

    async def _fake_get(path: str) -> Dict[str, Any]:
        return {"ok": True, "mineflayer": True}

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        return {"ok": False, "detail": "No data available for version 26.2"}

    monkeypatch.setattr(conn, "_ensure_bridge_running", _fake_ensure)
    monkeypatch.setattr(conn, "_get", _fake_get)
    monkeypatch.setattr(conn, "_post", _fake_post)

    async def _no_sleep(*_args: Any, **_kwargs: Any) -> None:
        return None

    # the re-probe of /health after a failed /connect waits 15 x 2 s: do not
    monkeypatch.setattr(connector_mod.asyncio, "sleep", _no_sleep)
    ok = await conn.connect({"host": "srv.example", "port": 25565}, lambda e: None)
    assert ok is False
    assert conn.last_error is not None
    assert "No data available for version 26.2" in conn.last_error
    assert "srv.example:25565" in conn.last_error


@pytest.mark.asyncio
async def test_connect_records_last_error_on_health_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = MinecraftConnector(FakeCtx())

    async def _fake_reachable() -> bool:
        return True

    monkeypatch.setattr(conn, "server_reachable", _fake_reachable)

    async def _fake_ensure() -> None:
        return None

    async def _fake_get(path: str) -> Dict[str, Any]:
        return {"ok": False, "detail": "connection refused"}

    monkeypatch.setattr(conn, "_ensure_bridge_running", _fake_ensure)
    monkeypatch.setattr(conn, "_get", _fake_get)
    monkeypatch.setattr("asyncio.sleep", _no_sleep)

    ok = await conn.connect({}, lambda e: None)
    assert ok is False
    assert conn.last_error is not None
    assert "connection refused" in conn.last_error


@pytest.mark.asyncio
async def test_connect_records_last_error_on_missing_mineflayer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = MinecraftConnector(FakeCtx())

    async def _fake_ensure() -> None:
        return None

    async def _fake_get(path: str) -> Dict[str, Any]:
        return {"ok": True, "mineflayer": False}

    async def _fake_reachable() -> bool:
        return True

    monkeypatch.setattr(conn, "server_reachable", _fake_reachable)

    monkeypatch.setattr(conn, "_ensure_bridge_running", _fake_ensure)
    monkeypatch.setattr(conn, "_get", _fake_get)

    ok = await conn.connect({}, lambda e: None)
    assert ok is False
    assert conn.last_error is not None
    assert "mineflayer" in conn.last_error


async def _no_sleep(*_args: Any, **_kwargs: Any) -> None:
    return None


@pytest.mark.asyncio
async def test_server_reachable_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """server_reachable() reports the world server's TCP reachability and the
    connect path aborts BEFORE spawning a bridge when it is down (the observed
    live ECONNREFUSED flap: sessions churned and chat history cleared every
    ~60s while the Minecraft server refused connections)."""

    conn = MinecraftConnector(FakeCtx())

    async def _fake_probe(host: str, port: int) -> bool:
        return host == "192.168.1.69" and port == 16269

    monkeypatch.setattr(conn, "_probe_server", _fake_probe)

    # Reachable server: connect proceeds past the probe (bridge mocked away).
    async def _fake_ensure() -> None:
        return None

    async def _fake_get(path: str) -> Dict[str, Any]:
        return {"ok": True, "mineflayer": True}

    async def _fake_post(
        path: str,
        payload: Dict[str, Any],
        timeout: float | None = None,
    ) -> Dict[str, Any]:
        return {"ok": True, "detail": "connected", "data": {"username": "2D"}}

    monkeypatch.setattr(conn, "_ensure_bridge_running", _fake_ensure)
    monkeypatch.setattr(conn, "_get", _fake_get)
    monkeypatch.setattr(conn, "_post", _fake_post)
    ok = await conn.connect({"host": "192.168.1.69", "port": 16269}, lambda e: None)
    assert ok is True

    # Unreachable server: connect fails fast with a clean reason and NO bridge
    # spawn (the mocked _ensure_bridge_running would raise if called).
    async def _boom_ensure() -> None:
        raise AssertionError("bridge must not spawn when the server is down")

    conn2 = MinecraftConnector(FakeCtx())
    monkeypatch.setattr(conn2, "_probe_server", _fake_probe)
    monkeypatch.setattr(conn2, "_ensure_bridge_running", _boom_ensure)
    ok2 = await conn2.connect({"host": "192.168.1.69", "port": 9999}, lambda e: None)
    assert ok2 is False
    assert "server unreachable" in (conn2.last_error or "")


# ---------------------------------------------------------------------------
# Skin URL validation (non-blocking sanity check).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/skin.png",
        "http://192.168.1.42:9009/skin.png",
        "https://example.com/path/to/skin.PNG",
        "https://example.com/skin.png?v=2",
    ],
)
def test_validate_skin_url_accepts_direct_png(url: str) -> None:
    assert MinecraftConnector._validate_skin_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://www.minecraftskins.com/skin/24225307/rekku/",  # page, not PNG
        "ftp://example.com/skin.png",  # wrong scheme
        "example.com/skin.png",  # no scheme
        "https://",  # no host
        "not a url",
    ],
)
def test_validate_skin_url_warns_on_invalid(url: str) -> None:
    assert MinecraftConnector._validate_skin_url(url) is not None


# ---------------------------------------------------------------------------
# Live skin re-apply on config change during an active session.
# ---------------------------------------------------------------------------


async def _skin_change(
    connected: bool, before: Any, after: Any
) -> tuple[List[bool], tuple]:
    conn = MinecraftConnector(FakeCtx())
    conn._connected = connected
    applied: List[bool] = []

    async def _fake_apply() -> None:
        applied.append(True)

    conn._apply_skin = _fake_apply  # type: ignore[method-assign]
    mc_settings.settings.values = {"MINECRAFT_SKIN_URL": before}
    last = ext_main._skin_settings()
    mc_settings.settings.values = {"MINECRAFT_SKIN_URL": after}
    now = await ext_main.reapply_skin_if_changed(conn.ctx, conn, last)
    return applied, now


@pytest.mark.asyncio
async def test_skin_config_change_reapplies_when_connected() -> None:
    """Editing the skin settings while connected re-applies the skin live."""
    applied, _ = await _skin_change(True, "", "https://example.com/skin.png")
    assert applied == [True]


@pytest.mark.asyncio
async def test_skin_config_change_noop_when_not_connected() -> None:
    """Editing the skin settings with no active session does nothing."""
    applied, _ = await _skin_change(False, "", "https://example.com/skin.png")
    assert applied == []


@pytest.mark.asyncio
async def test_skin_unchanged_is_not_reapplied() -> None:
    applied, _ = await _skin_change(True, "https://a/x.png", "https://a/x.png")
    assert applied == []


def test_annotate_known_players_labels_only_known_players() -> None:
    """Only a player whose exact username is in the map gets an identity label."""
    entities: List[Dict[str, Any]] = [
        {"name": "Remuraine", "kind": "player", "distance": 9},
        {"name": "Steve", "kind": "player", "distance": 20},
        {"name": "sheep", "kind": "mob", "distance": 2},
    ]
    out = MinecraftConnector._annotate_known_players(
        entities, {"remuraine": "Scar — your papa"}
    )
    labeled = [e for e in out if e.get("known_as")]
    assert [e["name"] for e in labeled] == ["Remuraine"]
    assert labeled[0]["known_as"] == "Scar — your papa"
    # Unknown player and non-player entities pass through untouched, and the
    # source list is never mutated.
    assert "known_as" not in out[1]
    assert "known_as" not in out[2]
    assert "known_as" not in entities[0]


def test_goal_deficit_excludes_entity_targets() -> None:
    """A living-entity goal target is never an inventory material."""
    conn = MinecraftConnector(FakeCtx())
    deficit = conn._compute_goal_deficit(
        {
            "description": "Shear the sheep beside me to gather wool",
            "target_kind": "entity",
            "target_name": "sheep",
        },
        {},
    )
    # No countable shortfall: the entity target must NOT surface as "0/1 sheep".
    assert deficit is None or all(
        e.get("item") != "sheep" for e in deficit.get("items", [])
    )

    block_deficit = conn._compute_goal_deficit(
        {
            "description": "Gather oak logs",
            "target_kind": "block",
            "target_name": "oak_log",
        },
        {"oak_log": 0},
    )
    assert block_deficit == {"items": [{"item": "oak_log", "have": 0, "need": 1}]}


_GOAL_STEPS: List[str] = [
    "Craft spruce planks from the 15 spruce logs I hold (4 planks per log) until I have a good stockpile",
    "Craft a crafting table from spruce planks if I don't already have enough (I already hold crafting_table x3)",
    "Place a crafting table at my current spot so I can use it as a workbench",
    "Craft a wooden pickaxe using 3 spruce planks and 2 sticks",
    "Pick up the crafted wooden pickaxe into my inventory",
    "Repeat plank/table placement as needed so I still hold spare planks for future tools",
    "Craft a wooden axe from 3 spruce planks and 2 sticks (axe shape)",
]


@pytest.mark.asyncio
async def test_advance_satisfied_steps() -> None:
    """Steps whose named products are in inventory auto-advance the pointer.

    Regression test for the observed live gap: the action beat is limited to
    one tool call per turn, so Synth never called update_goal(advance) and the
    pointer stayed at step 1/9 while she finished steps 1-5 (re-crafting a
    second crafting table because the stale step kept showing). The connector
    now advances deterministically from the inventory, stopping at the first
    step whose products are missing or not countable."""
    advances: List[int] = []

    async def complete_step(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        advances.append(len(advances))
        return {"status": "ok", "completed": False, "current_step": len(advances)}

    async def active(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"status": "active", "steps": _GOAL_STEPS, "current_step": 6}

    ctx = FakeCtx()
    ctx.answers["goals.complete_step"] = complete_step
    ctx.answers["goals.active"] = active
    conn = MinecraftConnector(ctx)
    goal: Dict[str, Any] = {
        "status": "active",
        "steps": _GOAL_STEPS,
        "current_step": 0,
    }
    inventory = {
        "spruce_planks": 50,
        "crafting_table": 3,
        "wooden_pickaxe": 2,
        "stick": 12,
    }
    out = await conn._advance_satisfied_steps(goal, inventory)
    # Steps 1-5 (indices 0-4) are satisfied and advance; the "Repeat as
    # needed" step (index 5) names no countable product and stops the walk.
    assert advances == [0, 1, 2, 3, 4]
    assert out is not None
    assert out["current_step"] == 6

    # A goal with no steps / non-active is untouched.
    assert await conn._advance_satisfied_steps(None, inventory) is None
    assert await conn._advance_satisfied_steps(
        {"status": "done", "steps": _GOAL_STEPS, "current_step": 0}, inventory
    ) == {"status": "done", "steps": _GOAL_STEPS, "current_step": 0}
