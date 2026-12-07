"""RetroXR extension: the door of the room.

The RetroXR mod (``xenu.synth_rift``) connects to ``/x/official/retroxr/ws/rift`` when the player
switches on the Synthetic Heart Rift Summoner. This module owns the handshake and the read loop,
and turns "the mod connected" into "she entered the world" through the Vessel's API
(``ctx.vessels.enter``). The body behind the socket is :class:`connector.RetroXRConnector`.

Frames of one connection are handled in order, one at a time, by a worker of its own, so a slow
handshake never holds the Core's socket thread and two frames never overtake each other.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

import convert as c
from connector import RetroXRConnector
from synth_sdk import exploration
from synth_sdk.runtime import Context


class Door:
    """The mod's socket: handshake, frames, goodbye or drop."""

    def __init__(self, ctx: Any, connector: RetroXRConnector) -> None:
        self.ctx = ctx
        self.connector = connector
        self._queues: dict[str, asyncio.Queue[str | None]] = {}
        self._workers: dict[str, asyncio.Future[None]] = {}

    # -- the Core's side of the socket

    def on_open(self, conn_id: str, path: str, query: dict[str, str]) -> bool:
        if path.strip("/") != c.SOCKET_PATH:
            return False
        self._queues[conn_id] = asyncio.Queue()
        self._workers[conn_id] = asyncio.ensure_future(self._serve(conn_id))
        return True

    def on_message(self, conn_id: str, frame: str | bytes) -> None:
        queue = self._queues.get(conn_id)
        if queue is not None and isinstance(frame, str):
            queue.put_nowait(frame)

    def on_closed(self, conn_id: str) -> None:
        queue = self._queues.get(conn_id)
        if queue is not None:
            queue.put_nowait(None)

    # -- one connection

    async def _refuse(self, conn_id: str, code: str, message: str) -> None:
        self.ctx.log.warning(f"refused: {code} ({message})")
        await self.ctx.web.ws_send(
            conn_id, json.dumps({"type": "error", "code": code, "message": message})
        )
        await self.ctx.web.ws_close(conn_id, 4400)

    async def _serve(self, conn_id: str) -> None:
        queue = self._queues[conn_id]
        try:
            hello = await self._handshake(conn_id, queue)
            if hello is None:
                return
            said_goodbye = False
            try:
                while True:
                    raw = await queue.get()
                    if raw is None:
                        break
                    try:
                        msg = json.loads(raw)
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if not isinstance(msg, dict):
                        continue
                    kind = msg.get("type")
                    if kind == "bye":
                        # The player sent her back (or switched the pod off): leaving on purpose ends the session.
                        said_goodbye = True
                        break
                    if kind == "request_assets":
                        names = msg.get("animations")
                        body = await self.connector.get_embodiment_assets(
                            [str(n) for n in names] if isinstance(names, list) else None
                        )
                        await self.connector.send_frame(
                            {"type": "assets", "assets": body or {}}
                        )
                        continue
                    await self.connector.handle_frame(msg)
            except Exception as exc:  # noqa: BLE001
                self.ctx.log.warning(f"socket error: {exc}")
            finally:
                await self._ended(conn_id, said_goodbye)
        finally:
            self._queues.pop(conn_id, None)
            self._workers.pop(conn_id, None)

    async def _handshake(
        self, conn_id: str, queue: "asyncio.Queue[str | None]"
    ) -> Dict[str, Any] | None:
        connector = self.connector
        try:
            raw = await asyncio.wait_for(queue.get(), timeout=c.HELLO_TIMEOUT_SEC)
            hello = json.loads(raw) if raw is not None else None
        except (asyncio.TimeoutError, json.JSONDecodeError, TypeError, ValueError):
            await self._refuse(
                conn_id, "bad_hello", "expected a JSON hello frame first"
            )
            return None
        if hello is None:
            return None
        if not isinstance(hello, dict) or hello.get("type") != "hello":
            await self._refuse(
                conn_id, "bad_hello", "the first frame must be type 'hello'"
            )
            return None
        try:
            protocol = int(hello.get("protocol") or 0)
        except (TypeError, ValueError):
            protocol = 0
        if protocol != c.PROTOCOL_VERSION:
            await self._refuse(
                conn_id,
                "protocol",
                f"this server speaks protocol {c.PROTOCOL_VERSION}, got {hello.get('protocol')!r}",
            )
            return None

        # A mod that was welcomed before names its session in ``hello.resume``: a room change or a blip dropped the
        # socket and it is back. The Vessel kept the session for its disconnect grace; the mod's new socket replaces
        # the old one even if the old one is not yet seen to be dead.
        resume = str(hello.get("resume") or "").strip()
        if connector.is_connected:
            if resume and resume == connector.session_token:
                self.ctx.log.info(
                    "the mod is back before its old socket was seen to drop: replacing it"
                )
                old = connector.conn
                connector.pause()
                if old is not None:
                    await self.ctx.web.ws_close(old)
            else:
                await self._refuse(conn_id, "busy", "a RetroXR rift is already open")
                return None
        connector.attach(conn_id, hello)
        try:
            result = await self.ctx.vessels.enter(c.ENVIRONMENT)
        except Exception as exc:  # noqa: BLE001
            connector.detach()
            await self._refuse(conn_id, "connect_failed", str(exc))
            return None
        if not result.get("ok"):
            connector.detach()
            await self._refuse(
                conn_id, "connect_failed", str(result.get("detail") or "refused")
            )
            return None

        session_id = result.get("session_id")
        # Resumed only when the session is the very one the mod held: past the grace the old one ended and this is new.
        resumed = bool(resume) and bool(session_id) and str(session_id) == resume
        if session_id:
            connector.session_token = str(session_id)
        assets: Dict[str, Any] | None = None
        try:
            assets = await connector.get_embodiment_assets()
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.warning(f"could not describe the body: {exc}")
        await connector.send_frame(
            {
                "type": "welcome",
                "protocol": c.PROTOCOL_VERSION,
                "session": session_id,
                "resumed": resumed,
                "assets": assets or {},
            }
        )
        self.ctx.log.info(
            f"rift {'resumed' if resumed else 'open'} (room={hello.get('room')!r}, session={session_id})"
        )
        # Now that she is welcomed: say what she is doing, then Karada's changes follow on their own.
        try:
            await connector.announce_state()
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.warning(f"could not announce her state: {exc}")
        return hello

    async def _ended(self, conn_id: str, said_goodbye: bool) -> None:
        connector = self.connector
        if not connector.owns(conn_id):
            # The mod resumed on a newer socket: that one is the rift now, and this one's end is not its end.
            self.ctx.log.info(
                "an old socket closed after the mod resumed on a new one: nothing to end"
            )
            return
        if said_goodbye:
            # Leaving on purpose ends the session through the Vessel so the recap is written once.
            try:
                await self.ctx.vessels.leave(c.ENVIRONMENT)
            except Exception as exc:  # noqa: BLE001
                self.ctx.log.warning(f"leaving failed: {exc}")
                connector.detach()
            self.ctx.log.info("rift closed (goodbye)")
        else:
            # The socket dropped (a room change, a lost network, a crash): the session is kept, frozen, for the
            # Vessel's disconnect grace; a mod that comes back with ``hello.resume`` picks it up, and past the
            # grace the Vessel ends it as a logout would.
            connector.pause()
            self.ctx.log.info(
                f"rift dropped: session {connector.session_token} kept for the grace window"
            )
        try:
            await self.ctx.web.ws_close(conn_id)
        except Exception:  # noqa: BLE001
            pass


async def main(ctx: Context) -> None:
    exploration.use_logger(ctx.log.debug, ctx.log.info, ctx.log.warning)
    connector = RetroXRConnector(ctx)
    door = Door(ctx, connector)
    ctx.vessels.serve(c.ENVIRONMENT, connector)
    ctx.karada.on_frame(connector.karada_frame)
    ctx.web.on_websocket(door.on_open, door.on_message, door.on_closed)
    await ctx.stopping.wait()
    await connector.disconnect()
