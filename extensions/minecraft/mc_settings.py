"""The settings the connector follows, readable at once.

The connector reads its settings from synchronous code (a reflex tick cannot wait for a message), so
they are kept here and refreshed in the background: the extension's own keys (``ctx.config``, declared
in the manifest) and the Vessel's tunables (``vessel.settings``: self-preservation, bases, quests...),
which every world's connector may follow and which the operator sets in the Vessel's settings.
"""

from __future__ import annotations

from typing import Any, Dict


class Settings:
    """``get_value(key, default)`` over the last values read."""

    def __init__(self) -> None:
        self.values: Dict[str, Any] = {}

    def get_value(self, key: str, default: Any = None, **_ignored: Any) -> Any:
        value = self.values.get(key)
        return default if value is None else value

    async def refresh(self, ctx: Any, name: str, synth_name: str | None = None) -> None:
        """Read the extension's keys and the Vessel's again. A source that cannot answer leaves
        what was read before."""
        fresh: Dict[str, Any] = {}
        try:
            fresh.update(await ctx.config.all())
        except Exception as exc:  # noqa: BLE001
            ctx.log.debug(f"settings not read: {exc}")
        try:
            fresh.update(await ctx.vessels.settings(name))
        except Exception as exc:  # noqa: BLE001
            ctx.log.debug(f"the Vessel's settings not read: {exc}")
        if synth_name:
            fresh["SYNTH_NAME"] = synth_name
        self.values.update(fresh)


#: The settings of this process (one connector).
settings = Settings()
