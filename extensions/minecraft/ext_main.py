"""Minecraft extension: the synth's body in a Minecraft world, through a Mineflayer bridge.

The connector (:mod:`connector`) is the body; the Mineflayer bridge (``bridge/minecraft_bridge.js``) is
a small Node.js program the extension starts when she enters the world (:mod:`mc_bridge`). Node.js and
the bridge's packages are not shipped here and not downloaded by this code: the manifest declares
them (``[[requires.runtimes]]``) and the Core provides them when the extension is installed.

What the Vessel keeps for every world (goals, bases, quests, the log of a visit, its tunables) comes
from its API; this module only wires the pieces and keeps the settings fresh.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict

import mc_settings
from connector import ENVIRONMENT, MinecraftConnector
from mc_bridge import BridgeProcess
from synth_sdk import exploration
from synth_sdk.runtime import Context

#: How often the settings are read again while the extension runs (the skin and the known players
#: follow what the operator types without a restart).
REFRESH_SEC = 10.0


class _ToLog(logging.Handler):
    """The ``synth.*`` loggers of the shared SDK modules and the connector go to the Core's log."""

    def __init__(self, ctx: Any) -> None:
        super().__init__(level=logging.DEBUG)
        self._ctx = ctx

    def emit(self, record: logging.LogRecord) -> None:
        write = {
            logging.DEBUG: self._ctx.log.debug,
            logging.INFO: self._ctx.log.info,
            logging.WARNING: self._ctx.log.warning,
        }.get(record.levelno, self._ctx.log.error)
        write(f"[{record.name}] {record.getMessage()}")


def bridge_settings() -> Dict[str, str]:
    """What the bridge process is told, from the settings (the bot's name follows hers)."""
    values = mc_settings.settings.values
    username = str(values.get("MINECRAFT_BOT_USERNAME_OVERRIDE") or "").strip()
    return {
        "BRIDGE_HOST": str(values.get("MINECRAFT_BRIDGE_HOST") or "127.0.0.1"),
        "BRIDGE_PORT": str(values.get("MINECRAFT_BRIDGE_PORT") or "8137"),
        "MC_SERVER_HOST": str(values.get("MINECRAFT_SERVER_HOST") or "127.0.0.1"),
        "MC_SERVER_PORT": str(values.get("MINECRAFT_SERVER_PORT") or "44383"),
        "MC_BOT_USERNAME": username or str(values.get("SYNTH_NAME") or "Synth"),
        "MC_VERSION": str(values.get("MINECRAFT_SERVER_VERSION") or ""),
    }


async def synth_name(ctx: Any) -> str:
    """Her name, for the bot's username (the persona's, as the Vessel describes her body)."""
    try:
        body = await ctx.vessels.describe_body(ENVIRONMENT, [])
        return str(body.get("name") or "").strip()
    except Exception as exc:  # noqa: BLE001
        ctx.log.debug(f"her name is not known: {exc}")
        return ""


async def reapply_skin_if_changed(
    ctx: Any, connector: MinecraftConnector, last: tuple[Any, ...]
) -> tuple[Any, ...]:
    """A skin changed in the settings while she is in the world is applied at once. Returns the
    skin settings now in force (to compare with on the next reading)."""
    skin = _skin_settings()
    if skin != last and connector.is_connected:
        ctx.log.info("skin settings changed: re-applying the skin")
        await connector._apply_skin()
    return skin


async def keep_settings_fresh(ctx: Any, connector: MinecraftConnector) -> None:
    """Read the settings again from time to time."""
    last_skin = _skin_settings()
    while not ctx.stopping.is_set():
        await asyncio.sleep(REFRESH_SEC)
        await mc_settings.settings.refresh(ctx, ENVIRONMENT)
        last_skin = await reapply_skin_if_changed(ctx, connector, last_skin)


def _skin_settings() -> tuple[Any, ...]:
    values = mc_settings.settings.values
    return (
        values.get("MINECRAFT_SKIN_URL"),
        values.get("MINECRAFT_SKIN_MODEL"),
        values.get("MINECRAFT_SKIN_COMMAND_TEMPLATES"),
    )


async def main(ctx: Context) -> None:
    handler = _ToLog(ctx)
    for name in ("synth",):
        logging.getLogger(name).addHandler(handler)
        logging.getLogger(name).setLevel(logging.DEBUG)
    exploration.use_logger(ctx.log.debug, ctx.log.info, ctx.log.warning)
    await mc_settings.settings.refresh(ctx, ENVIRONMENT, await synth_name(ctx))
    here = Path(__file__).resolve().parent
    bridge = BridgeProcess(
        node=ctx.runtime("node"),
        script=here / "bridge" / "minecraft_bridge.js",
        data_dir=ctx.data_dir,
        settings=bridge_settings,
        log=ctx.log,
    )
    connector = MinecraftConnector(ctx, bridge)
    ctx.vessels.serve(ENVIRONMENT, connector)
    refresher = asyncio.ensure_future(keep_settings_fresh(ctx, connector))
    if mc_settings.settings.get_value("MINECRAFT_BRIDGE_RUN_AT_START", False):
        started = await bridge.start()
        if not started.get("ok"):
            ctx.log.warning(
                f"the bridge was not started at boot: {started.get('detail')}"
            )
    try:
        await ctx.stopping.wait()
    finally:
        refresher.cancel()
        await connector.disconnect()
        await bridge.stop()
        logging.getLogger("synth").removeHandler(handler)
