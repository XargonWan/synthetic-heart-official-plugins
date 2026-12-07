"""A world's goal resolvers and the history judge of the Minecraft connector (no bridge, no Core)."""

from __future__ import annotations

from typing import Any

from mc_testkit import FakeCtx, MinecraftConnector, WorldState
from mc_testkit import mc_target_names as tn

# --- Minecraft adapter: derive_products -------------------------------------


def test_derive_products_matches_tools_and_intermediates() -> None:
    assert tn.derive_products("craft a wooden pickaxe") == ["wooden_pickaxe"]
    assert tn.derive_products("make a crafting table") == ["crafting_table"]
    assert tn.derive_products("build a furnace to smelt iron") == ["furnace"]


def test_derive_products_spaced_form() -> None:
    assert "stone_pickaxe" in tn.derive_products("I want a stone pickaxe")


def test_derive_products_empty_and_none() -> None:
    assert tn.derive_products(None) == []
    assert tn.derive_products("") == []
    assert tn.derive_products("explore the caves") == []


def test_derive_products_distinct_in_match_order() -> None:
    result = tn.derive_products("craft a crafting table then a wooden pickaxe")
    assert set(result) == {"crafting_table", "wooden_pickaxe"}


# --- Quantity derivation (target_names.derive_quantity) ----------------------


def test_derive_quantity_number_before_id() -> None:
    assert tn.derive_quantity("gather 20 oak logs", "oak_log") == 20
    assert tn.derive_quantity("craft 3 crafting tables", "crafting_table") == 3
    assert tn.derive_quantity("mine 8 stone", "stone") == 8


def test_derive_quantity_x_suffix() -> None:
    assert tn.derive_quantity("oak logs x20", "oak_log") == 20
    assert tn.derive_quantity("crafting tables x4", "crafting_table") == 4


def test_derive_quantity_stack() -> None:
    assert tn.derive_quantity("a stack of oak logs", "oak_log") == 64
    assert tn.derive_quantity("2 stacks of oak logs", "oak_log") == 128


def test_derive_quantity_default_one() -> None:
    assert tn.derive_quantity("gather oak logs", "oak_log") == 1
    assert tn.derive_quantity(None, "oak_log") == 1
    assert tn.derive_quantity("gather 20 oak logs", "") == 1
    assert tn.derive_quantity("gather 20 oak logs", "torch") == 1


def test_derive_product_quantities_map() -> None:
    # Note: ``oak_log`` is a BLOCK target (not a product), so it is absent here.
    assert tn.derive_product_quantities(
        "craft 3 crafting tables and 2 wooden pickaxes"
    ) == {"crafting_table": 3, "wooden_pickaxe": 2}
    assert tn.derive_product_quantities("craft a wooden pickaxe") == {
        "wooden_pickaxe": 1
    }
    assert tn.derive_product_quantities(None) == {}


def test_derive_quantity_on_block_target() -> None:
    # A gather goal's quantity is derived against the block target id.
    assert tn.derive_quantity("gather 20 oak logs", "oak_log") == 20
    assert tn.derive_quantity("mine 8 stone", "stone") == 8


# --- Minecraft adapter: evaluate_goal_completion_from_history ---------------
#
# History-based goal completion (TASK 1). Many goals leave no inventory trace
# (place a block, kill a mob, say something), so the inventory scan alone never
# marks them done. This half inspects the session's ``vessel_activity_log`` and
# confirms completion when a SUCCESSFUL action row matches the goal's concrete
# structural target id. Matching is purely structural, by canonical Minecraft
# id — never by parsing free text. Fully fail-safe.


def _patch_rows(monkeypatch: Any, rows: list[dict[str, Any]]) -> None:
    """Make the Vessel's activity log of a visit answer with ``rows``."""

    async def _activity(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return rows

    _CTX.answers["vessels.activity"] = _activity


_CTX = FakeCtx()


def _conn():
    return MinecraftConnector(_CTX)


async def test_history_no_goal_or_session_is_unsatisfied(monkeypatch: Any) -> None:
    conn = _conn()
    assert (await conn.evaluate_goal_completion_from_history(None, "s1"))[
        "satisfied"
    ] is False
    assert (
        await conn.evaluate_goal_completion_from_history(
            {"target_kind": "block", "target_name": "stone"}, None
        )
    )["satisfied"] is False


async def test_history_block_place_matches_placed_block(monkeypatch: Any) -> None:
    _patch_rows(
        monkeypatch,
        [{"event_type": "action_place", "metadata": {"target": "oak_planks"}}],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"target_kind": "block", "target_name": "oak_planks"}, "s1"
    )
    assert res["satisfied"] is True
    assert res["reason"] == "action_in_history"
    assert res["item"] == "oak_planks"
    assert res["event_type"] == "action_place"


async def test_history_block_mine_matches(monkeypatch: Any) -> None:
    _patch_rows(
        monkeypatch,
        [{"event_type": "action_mine", "metadata": {"name": "iron_ore"}}],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"target_kind": "block", "target_name": "iron_ore"}, "s1"
    )
    assert res["satisfied"] is True


async def test_history_entity_kill_matches(monkeypatch: Any) -> None:
    _patch_rows(
        monkeypatch,
        [{"event_type": "action_attack", "metadata": {"target": "zombie"}}],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"target_kind": "entity", "target_name": "zombie"}, "s1"
    )
    assert res["satisfied"] is True
    assert res["item"] == "zombie"


async def test_history_craft_product_matches(monkeypatch: Any) -> None:
    _patch_rows(
        monkeypatch,
        [{"event_type": "action_craft", "metadata": {"item": "wooden_pickaxe"}}],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"description": "craft a wooden pickaxe"}, "s1"
    )
    assert res["satisfied"] is True
    assert res["item"] == "wooden_pickaxe"


async def test_history_wrong_event_type_does_not_match(monkeypatch: Any) -> None:
    # A block target must NOT be satisfied by an entity-kill event, even if the
    # id happened to appear — event class and id must both line up.
    _patch_rows(
        monkeypatch,
        [{"event_type": "action_attack", "metadata": {"target": "stone"}}],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"target_kind": "block", "target_name": "stone"}, "s1"
    )
    assert res["satisfied"] is False


async def test_history_wrong_id_does_not_match(monkeypatch: Any) -> None:
    _patch_rows(
        monkeypatch,
        [{"event_type": "action_mine", "metadata": {"target": "dirt"}}],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"target_kind": "block", "target_name": "diamond_ore"}, "s1"
    )
    assert res["satisfied"] is False


async def test_history_empty_rows_is_unsatisfied(monkeypatch: Any) -> None:
    _patch_rows(monkeypatch, [])
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"target_kind": "block", "target_name": "stone"}, "s1"
    )
    assert res["satisfied"] is False


async def test_history_loader_error_is_failsafe(monkeypatch: Any) -> None:
    async def _boom(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        raise RuntimeError("db down")

    _patch_rows(monkeypatch, [])
    _CTX.answers["vessels.activity"] = _boom
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"target_kind": "block", "target_name": "stone"}, "s1"
    )
    assert res["satisfied"] is False


async def test_history_failed_action_row_is_not_satisfied(monkeypatch: Any) -> None:
    # A craft ATTEMPT that failed (logged with ``_result.ok: False``, e.g. no
    # recipe / not enough materials) must NOT auto-complete the goal — otherwise
    # a goal is closed from a failed attempt and the body just walks around with
    # nothing to pursue (the reported bug).
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_craft",
                "metadata": {
                    "item": "wooden_pickaxe",
                    "_result": {"ok": False, "detail": "no craftable recipe"},
                },
            }
        ],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"description": "craft a wooden pickaxe"}, "s1"
    )
    assert res["satisfied"] is False


async def test_history_failed_block_action_row_is_not_satisfied(
    monkeypatch: Any,
) -> None:
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_mine",
                "metadata": {
                    "target": "stone",
                    "_result": {"ok": False, "detail": "need a better tool"},
                },
            }
        ],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"target_kind": "block", "target_name": "stone"}, "s1"
    )
    assert res["satisfied"] is False


async def test_history_successful_action_row_is_satisfied(monkeypatch: Any) -> None:
    # A craft attempt that SUCCEEDED (``_result.ok: True``) is real progress and
    # still auto-completes the goal.
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_craft",
                "metadata": {
                    "item": "wooden_pickaxe",
                    "_result": {"ok": True, "detail": "crafted 1x wooden_pickaxe"},
                },
            }
        ],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"description": "craft a wooden pickaxe"}, "s1"
    )
    assert res["satisfied"] is True
    assert res["item"] == "wooden_pickaxe"


# --- Multi-part build-goal churn regression ---------------------------------
#
# Root-cause fix: a multi-part goal (e.g. "gather wood, craft a door and a
# torch, build four walls and a roof") must NOT auto-complete from a single
# ingredient. Previously the debrief completed the whole goal the moment ANY
# one named product sat in the inventory, or ANY one intermediate action
# (collect_block oak_log) matched a derived raw-material target — so the
# cottage goal was declared done mid-way and the will beat re-authored the
# same goal every ~60s. Now ALL named products must be satisfied, and a
# raw-material target never completes a goal that names products.


async def test_inventory_multipart_goal_needs_all_products() -> None:
    conn = _conn()
    goal = {
        "description": (
            "Finish our snug little wooden cottage — a real little home with "
            "a warm torch glowing inside, a crafting table, and four walls "
            "with a roof over our heads."
        ),
    }
    # Only ONE named product (torch) is present — the goal must NOT be done.
    state = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"torch": 1, "oak_planks": 24}},
    )
    res = await conn.evaluate_goal_completion(goal, state)
    assert res["satisfied"] is False
    # All named products present — now it is satisfied.
    state2 = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"torch": 1, "oak_planks": 24, "crafting_table": 1}},
    )
    res2 = await conn.evaluate_goal_completion(goal, state2)
    assert res2["satisfied"] is True


async def test_inventory_raw_target_does_not_complete_product_goal() -> None:
    # "gather a bit more wood, craft a door and a torch" derives oak_log as a
    # target — but the goal NAMES products, so having oak_log in inventory is
    # progress, not completion.
    conn = _conn()
    goal = {
        "description": (
            "gather a bit more wood, craft a wooden door and a torch, then "
            "build four walls and a roof for our cottage"
        ),
    }
    state = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"oak_log": 20, "oak_planks": 4}},
    )
    res = await conn.evaluate_goal_completion(goal, state)
    assert res["satisfied"] is False
    # Adding the named torch satisfies the full product set.
    state2 = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"oak_log": 20, "oak_planks": 4, "torch": 2}},
    )
    res2 = await conn.evaluate_goal_completion(goal, state2)
    assert res2["satisfied"] is True


async def test_inventory_single_gather_goal_still_completes() -> None:
    # A pure gather goal (no products named) must keep auto-completing from the
    # target in inventory.
    conn = _conn()
    state = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"oak_log": 5}},
    )
    res = await conn.evaluate_goal_completion({"description": "gather oak logs"}, state)
    assert res["satisfied"] is True
    assert res["reason"] == "target_in_inventory"


async def test_inventory_stepped_goal_not_auto_completed() -> None:
    # A goal carrying a step plan drives its own progression — the debrief must
    # not close it from a partial inventory match.
    conn = _conn()
    goal = {
        "description": "craft a crafting table and a wooden pickaxe",
        "steps": ["craft planks", "craft a crafting table", "craft a pickaxe"],
        "current_step": 1,
    }
    state = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"crafting_table": 1, "wooden_pickaxe": 1}},
    )
    res = await conn.evaluate_goal_completion(goal, state)
    assert res["satisfied"] is False


async def test_history_multipart_goal_needs_all_products(monkeypatch: Any) -> None:
    # The observed churn: a cottage goal was auto-completed because a single
    # ``collect_block oak_log`` row matched a derived raw-material target. Now
    # a goal that names products requires ALL of them to be crafted.
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_collect_block",
                "metadata": {"name": "oak_log", "_result": {"ok": True}},
            }
        ],
    )
    conn = _conn()
    goal = {
        "description": (
            "gather a bit more wood, craft a wooden door and a torch, then "
            "build four walls and a roof for our cottage"
        ),
    }
    res = await conn.evaluate_goal_completion_from_history(goal, "s1")
    assert res["satisfied"] is False
    # Crafting the named product (torch) now satisfies the full product set.
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_craft",
                "metadata": {"item": "torch", "_result": {"ok": True}},
            }
        ],
    )
    res2 = await conn.evaluate_goal_completion_from_history(goal, "s1")
    assert res2["satisfied"] is True


async def test_history_single_gather_goal_still_completes(monkeypatch: Any) -> None:
    # A pure gather goal (no products named) keeps completing from a successful
    # block action.
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_collect_block",
                "metadata": {"name": "oak_log", "_result": {"ok": True}},
            }
        ],
    )
    conn = _conn()
    res = await conn.evaluate_goal_completion_from_history(
        {"description": "gather oak logs"}, "s1"
    )
    assert res["satisfied"] is True


async def test_history_stepped_goal_not_auto_completed(monkeypatch: Any) -> None:
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_craft",
                "metadata": {"item": "wooden_pickaxe", "_result": {"ok": True}},
            }
        ],
    )
    conn = _conn()
    goal = {
        "description": "craft a wooden pickaxe",
        "steps": ["gather wood", "craft planks", "craft sticks", "craft a pickaxe"],
        "current_step": 1,
    }
    res = await conn.evaluate_goal_completion_from_history(goal, "s1")
    assert res["satisfied"] is False


# --- Quantity-aware completion regression -----------------------------------
#
# A goal like "gather 20 oak logs" must not auto-complete when only a few logs
# are held — the goal text's stated count is the bar. Both debrief hooks honour
# the quantity.


async def test_quantity_inventory_needs_stated_count() -> None:
    conn = _conn()
    goal = {"description": "gather 20 oak logs"}
    # 5 logs is NOT enough for "20 oak logs".
    state = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"oak_log": 5}},
    )
    res = await conn.evaluate_goal_completion(goal, state)
    assert res["satisfied"] is False
    # 20 logs satisfies it.
    state2 = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"oak_log": 20}},
    )
    res2 = await conn.evaluate_goal_completion(goal, state2)
    assert res2["satisfied"] is True


async def test_quantity_inventory_stack_of() -> None:
    conn = _conn()
    goal = {"description": "gather a stack of oak logs"}
    # 30 is short of a full stack (64).
    state = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"oak_log": 30}},
    )
    assert (await conn.evaluate_goal_completion(goal, state))["satisfied"] is False
    state2 = WorldState(
        environment="minecraft",
        extra={"inventory_counts": {"oak_log": 64}},
    )
    assert (await conn.evaluate_goal_completion(goal, state2))["satisfied"] is True


async def test_quantity_products_need_each_stated_count() -> None:
    conn = _conn()
    goal = {"description": "craft 3 crafting tables and 2 wooden pickaxes"}
    state = WorldState(
        environment="minecraft",
        extra={
            "inventory_counts": {"crafting_table": 3, "wooden_pickaxe": 1},
        },
    )
    # wooden_pickaxe is short (need 2) — goal must NOT be done.
    assert (await conn.evaluate_goal_completion(goal, state))["satisfied"] is False
    state2 = WorldState(
        environment="minecraft",
        extra={
            "inventory_counts": {"crafting_table": 3, "wooden_pickaxe": 2},
        },
    )
    assert (await conn.evaluate_goal_completion(goal, state2))["satisfied"] is True


async def test_quantity_history_sums_collected(monkeypatch: Any) -> None:
    # "gather 20 oak logs": the session's successful collects sum toward 20.
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_collect_block",
                "metadata": {
                    "name": "oak_log",
                    "_result": {"ok": True, "data": {"collected": 12}},
                },
            },
            {
                "event_type": "action_collect_block",
                "metadata": {
                    "name": "oak_log",
                    "_result": {"ok": True, "data": {"collected": 5}},
                },
            },
        ],
    )
    conn = _conn()
    goal = {"description": "gather 20 oak logs"}
    # 12 + 5 = 17 < 20 -> not satisfied.
    assert (await conn.evaluate_goal_completion_from_history(goal, "s1"))[
        "satisfied"
    ] is False
    # One more successful collect of 3 pushes it to 20.
    _patch_rows(
        monkeypatch,
        [
            {
                "event_type": "action_collect_block",
                "metadata": {
                    "name": "oak_log",
                    "_result": {"ok": True, "data": {"collected": 12}},
                },
            },
            {
                "event_type": "action_collect_block",
                "metadata": {
                    "name": "oak_log",
                    "_result": {"ok": True, "data": {"collected": 5}},
                },
            },
            {
                "event_type": "action_collect_block",
                "metadata": {
                    "name": "oak_log",
                    "_result": {"ok": True, "data": {"collected": 3}},
                },
            },
        ],
    )
    assert (await conn.evaluate_goal_completion_from_history(goal, "s1"))[
        "satisfied"
    ] is True


async def test_quantity_history_rows_without_count_count_as_one(
    monkeypatch: Any,
) -> None:
    # Older rows carry no ``_result.data.collected`` — each match still counts
    # as one, so "gather 2 oak logs" needs two successful collect rows.
    _patch_rows(
        monkeypatch,
        [
            {"event_type": "action_collect_block", "metadata": {"name": "oak_log"}},
        ],
    )
    conn = _conn()
    goal = {"description": "gather 2 oak logs"}
    assert (await conn.evaluate_goal_completion_from_history(goal, "s1"))[
        "satisfied"
    ] is False
    _patch_rows(
        monkeypatch,
        [
            {"event_type": "action_collect_block", "metadata": {"name": "oak_log"}},
            {"event_type": "action_collect_block", "metadata": {"name": "oak_log"}},
        ],
    )
    assert (await conn.evaluate_goal_completion_from_history(goal, "s1"))[
        "satisfied"
    ] is True


# --- Goal-deficit cue (world-state shortfall, have/need) --------------------
#
# The connector surfaces what the ACTIVE goal still needs so the will/action
# beats can pick the concrete "gather the missing quantity" step.


def test_goal_deficit_reports_short_items() -> None:
    conn = _conn()
    goal = {
        "description": "gather 20 oak logs and craft 3 crafting tables",
    }
    deficit = conn._compute_goal_deficit(goal, {"oak_log": 5, "crafting_table": 2})
    assert deficit is not None
    items = {entry["item"]: entry for entry in deficit["items"]}
    assert items["oak_log"]["have"] == 5
    assert items["oak_log"]["need"] == 20
    assert items["crafting_table"]["have"] == 2
    assert items["crafting_table"]["need"] == 3


def test_goal_deficit_none_when_satisfied() -> None:
    conn = _conn()
    goal = {"description": "gather 20 oak logs"}
    assert conn._compute_goal_deficit(goal, {"oak_log": 25}) is None
    assert conn._compute_goal_deficit(None, {"oak_log": 1}) is None
    # An empty inventory still reports the shortfall (have 0, need 20).
    deficit = conn._compute_goal_deficit(goal, {})
    assert deficit is not None
    assert deficit["items"][0]["need"] == 20
