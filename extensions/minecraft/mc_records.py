"""What she wants, where she lives and how far she has come in Minecraft, kept by the Vessel.

The Vessel keeps goals, bases and quests for every world (the Goals component and the Vessel's own
stores) and offers them to an extension through its API (``ctx.goals``, ``ctx.bases``,
``ctx.quests``). This module gives the connector the small surface it always used (``get_active_goal``,
``set_goal``, ``list_bases``...) on top of those calls, with the scope pinned to this connector and to
the server she is on (``set_active_world``): what was stored before is what is found.

Every call is fail-safe: a Vessel that cannot answer degrades to "nothing" and never breaks the
connector.
"""

from __future__ import annotations

from typing import Any, Dict, List

import mc_quests

STATUS_DONE = "done"
STATUS_ABANDONED = "abandoned"
NONE = "none"


def _clean(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text[:64] or NONE


class Records:
    """Goals, bases and quests of one connector, on the server she is on."""

    def __init__(self, ctx: Any, name: str = "minecraft") -> None:
        self.ctx = ctx
        self.name = name
        self.world = NONE

    # ------------------------------------------------------------------- scope

    def set_active_world(self, world: str | None) -> None:
        """Pin the server slug every later call is scoped to."""
        self.world = _clean(world)

    def get_active_world(self) -> str:
        return self.world

    def _debug(self, what: str, exc: Exception) -> None:
        self.ctx.log.debug(f"{what} unavailable: {type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------- goals

    async def get_active_goal(self) -> Dict[str, Any] | None:
        try:
            return await self.ctx.goals.active(self.name, self.world)
        except Exception as exc:  # noqa: BLE001
            self._debug("goals", exc)
            return None

    async def list_recent_goals(self, limit: int = 10) -> List[Dict[str, Any]]:
        try:
            return await self.ctx.goals.recent(self.name, self.world, limit=limit)
        except Exception as exc:  # noqa: BLE001
            self._debug("goals", exc)
            return []

    async def set_goal(
        self,
        description: str,
        session_id: str | None = None,
        note: str | None = None,
        destination: Any = None,
        steps: Any = None,
        target_kind: Any = None,
        target_name: Any = None,
    ) -> Dict[str, Any]:
        """Adopt a self-authored goal (the previous one of this server is let go)."""
        try:
            return dict(
                await self.ctx.goals.add(
                    self.name,
                    description,
                    world=self.world,
                    note=note,
                    steps=list(steps) if isinstance(steps, (list, tuple)) else None,
                    session_id=session_id,
                    destination=destination if isinstance(destination, dict) else None,
                    target_kind=str(target_kind) if target_kind else None,
                    target_name=str(target_name) if target_name else None,
                )
            )
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "message": f"goals_unavailable: {exc}"}

    async def update_active_goal(
        self,
        note: str | None = None,
        status: str | None = None,
        destination: Any = None,
        steps: Any = None,
        current_step: Any = None,
        advance: bool = False,
        target_kind: Any = None,
        target_name: Any = None,
    ) -> Dict[str, Any]:
        """Annotate, re-plan, re-aim, advance, complete or drop the active goal.

        What the model's own ``update_goal`` action sends all at once is done here one operation
        at a time, in the order a person would: the plan, the step, the aim, the note, advancing,
        and last whether it is done or let go. The answer is the last operation's.
        """
        goals, name, world = self.ctx.goals, self.name, self.world
        result: Dict[str, Any] = {"status": "ok", "message": "nothing to update"}
        try:
            if steps is not None:
                result = dict(
                    await goals.set_plan(
                        name, [str(s) for s in steps or []], world=world
                    )
                )
            if current_step is not None and result.get("status") == "ok":
                try:
                    result = dict(
                        await goals.set_step(name, int(current_step), world=world)
                    )
                except (TypeError, ValueError):
                    pass
            if (destination is not None or target_kind is not None) and result.get(
                "status"
            ) == "ok":
                result = dict(
                    await goals.retarget(
                        name,
                        world=world,
                        destination=destination
                        if isinstance(destination, dict)
                        else None,
                        target_kind=str(target_kind) if target_kind else None,
                        target_name=str(target_name) if target_name else None,
                    )
                )
            if note and status not in (STATUS_DONE, STATUS_ABANDONED):
                if result.get("status") == "ok":
                    result = dict(await goals.note(name, str(note), world=world))
            if advance and result.get("status") == "ok":
                stepped = dict(await goals.complete_step(name, world=world, note=note))
                # A goal with no plan has a single implicit step: advancing it is a no-op.
                if stepped.get("message") != "no_steps":
                    result = stepped
            if status == STATUS_DONE and result.get("status") == "ok":
                result = dict(await goals.complete(name, world=world, note=note))
            elif status == STATUS_ABANDONED and result.get("status") == "ok":
                result = dict(await goals.abandon(name, world=world, note=note))
            return result
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "message": f"goals_unavailable: {exc}"}

    # ------------------------------------------------------------------- bases

    async def list_bases(self, limit: int = 50) -> List[Dict[str, Any]]:
        try:
            return await self.ctx.bases.all(self.name, self.world, limit=limit)
        except Exception as exc:  # noqa: BLE001
            self._debug("bases", exc)
            return []

    async def get_nearest_base(self, position: Any) -> Dict[str, Any] | None:
        if not isinstance(position, dict):
            return None
        try:
            return await self.ctx.bases.nearest(self.name, position, self.world)
        except Exception as exc:  # noqa: BLE001
            self._debug("bases", exc)
            return None

    async def set_base(
        self,
        name: str,
        anchor: Any = None,
        box: Any = None,
        kind: str | None = None,
        note: str | None = None,
        session_id: str | None = None,
    ) -> Dict[str, Any]:
        try:
            return dict(
                await self.ctx.bases.set(
                    self.name,
                    name,
                    world=self.world,
                    anchor=anchor if isinstance(anchor, dict) else None,
                    box=box if isinstance(box, dict) else None,
                    kind=kind,
                    note=note,
                    session_id=session_id,
                )
            )
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "message": f"bases_unavailable: {exc}"}

    # ------------------------------------------------------------------ quests

    async def register_questline(self) -> Dict[str, Any]:
        """Register the Ender Dragon questline (idempotent: progress is kept)."""
        try:
            ordered = [
                {**quest, "order_index": index}
                for index, quest in enumerate(mc_quests.QUESTLINE)
            ]
            return dict(
                await self.ctx.quests.register(self.name, ordered, world=self.world)
            )
        except Exception as exc:  # noqa: BLE001
            self._debug("quests", exc)
            return {"status": "error"}

    async def get_active_quest(self) -> Dict[str, Any] | None:
        try:
            return await self.ctx.quests.active(self.name, self.world)
        except Exception:  # noqa: BLE001
            return None

    async def complete_quest(self, quest_id: str) -> Dict[str, Any]:
        try:
            return dict(
                await self.ctx.quests.complete(self.name, quest_id, world=self.world)
            )
        except Exception:  # noqa: BLE001
            return {"status": "error"}

    async def record_kill(self, mob_kind: str, amount: int = 1) -> Dict[str, Any]:
        try:
            return dict(
                await self.ctx.quests.record_kill(
                    self.name, mob_kind, world=self.world, amount=amount
                )
            )
        except Exception:  # noqa: BLE001
            return {"status": "error"}
