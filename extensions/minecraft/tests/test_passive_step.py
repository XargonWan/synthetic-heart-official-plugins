"""The Vessel's lowest layer in Minecraft: a free body walks about, and touches nothing."""

from __future__ import annotations

from typing import Any

import pytest

from test_motor import _FakeConnector  # the stubbed connector the motor tests use


_LEASE = {"tick": 1, "max_ticks": 12, "expired": False}
_NEAR_LOG = [{"kind": "block", "target": "oak_log", "verb": "mine", "distance": 1.0}]


@pytest.mark.asyncio
async def test_a_free_body_walks_along_its_heading() -> None:
    conn = _FakeConnector(affordances=[])
    result = await conn.passive_step(_LEASE)
    assert result["acted"] is True and result["reason"] == "passive_activity"
    assert [verb for verb, _ in conn.calls] == ["goto"]


@pytest.mark.asyncio
async def test_nothing_in_reach_is_mined_or_used() -> None:
    """A goal-less body that digs whatever is near is the floor-vandalism bug."""
    conn = _FakeConnector(affordances=_NEAR_LOG)
    await conn.passive_step(_LEASE)
    assert all(verb not in ("mine", "use", "attack") for verb, _ in conn.calls)


@pytest.mark.asyncio
async def test_the_heading_holds_while_the_lease_runs_and_turns_when_it_expires() -> None:
    conn = _FakeConnector(affordances=[])
    before = conn._explore_heading
    await conn.passive_step(_LEASE)
    assert conn._explore_heading == before
    await conn.passive_step({"tick": 12, "max_ticks": 12, "expired": True})
    assert conn._explore_heading != before


@pytest.mark.asyncio
async def test_not_connected_and_deliberate_action_are_left_alone() -> None:
    assert (await _FakeConnector(connected=False).passive_step(_LEASE))["reason"] == "not_connected"
    busy = _FakeConnector()
    busy._deliberate_in_flight = 1
    assert (await busy.passive_step(_LEASE))["reason"] == "deliberate_action_in_flight"
    assert busy.calls == []


@pytest.mark.asyncio
async def test_a_bridge_failure_never_raises_into_the_scheduler() -> None:
    conn = _FakeConnector(raise_in_act=True)
    result: dict[str, Any] = await conn.passive_step(_LEASE)
    assert result == {"acted": False, "reason": "passive_step_error"}
