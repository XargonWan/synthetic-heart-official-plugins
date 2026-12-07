"""The RetroXR connector: her body in a VR retro-gaming room, over the mod's WebSocket.

Unlike Minecraft, where the Core starts a bridge and polls it, the world comes to the synth:
the mod opens a socket to this extension when the player switches on the Rift Summoner
(see ``ext_main.py``). That socket IS the embodiment. This module is the body behind it: it
turns the mod's frames into events and state, her verbs into ``action`` frames, and keeps
the idle beat's facts (what is around her, what she did lately, whether her body is busy).

It talks to the Core only through the API (``ctx``): the Vessel (enter, leave, her body,
how long a verb kept her busy), Goals, the voice, Karada. No ``core`` import.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import itertools
import json
import time
import wave
from pathlib import Path
from typing import Any, Dict

import convert as c
from synth_sdk.exploration import (
    Candidate,
    ExplorerMixin,
    Hazard,
    LookResult,
    Probe,
    Vec,
    WalkResult,
    as_vec,
    flat_dist,
)
from synth_sdk.vessel import ActionResult, VesselConnector

#: How long a `say` holds its text for the first sentence of its voice before the text goes alone.
SAY_HOLD_SEC = 8.0
#: What she did lately, kept for the idle prompt: how many entries, and how long each may be.
JOURNAL_MAX = 12
JOURNAL_TEXT_MAX = 110
#: A resumed session gets no ``out`` frame: she counts as ready this long after the mod attached.
RESUME_READY_SEC = 45.0
#: How long the mod has to answer one action frame, and one that takes a while in the room.
ACTION_TIMEOUT_SEC = 20.0
LONG_ACTION_TIMEOUT_SEC = 90.0
LONG_VERBS = frozenset(
    {"move", "follow", "pick_up", "put_down", "hand_over", "sit", "combine", "operate"}
)
#: What a mod that says nothing about it (an old one) is taken to do.
DEFAULT_DECLARED = frozenset({"say", "move", "look", "status", "emote"})


def wav_seconds(path: Path | str) -> float | None:
    """How long a WAV clip lasts; ``None`` for anything else (the pacing then just does not wait)."""
    try:
        with wave.open(str(path), "rb") as clip:
            rate = clip.getframerate()
            return clip.getnframes() / float(rate) if rate else None
    except Exception:  # noqa: BLE001 - not a WAV: no pacing
        return None


class RetroXRConnector(ExplorerMixin, VesselConnector):
    """Rift Vessel connector for the RetroXR room, over the mod's WebSocket."""

    EXPLORE_WORLD = c.ENVIRONMENT
    uses_idle_beat = True
    remembers_chat = True
    core_verb_descriptions = c.CORE_VERB_DESCRIPTIONS

    def __init__(self, ctx: Any) -> None:
        super().__init__()
        self.ctx = ctx
        self._conn: str | None = None
        self._connected = False
        self._hello: Dict[str, Any] = {}
        self._state: Dict[str, Any] = {}
        # What she held and when she let go of it (``time.monotonic()``): only to say "you just let go of X" briefly.
        self._let_go = ""
        self._let_go_at: float | None = None
        self._pending: Dict[int, asyncio.Future[ActionResult]] = {}
        self._ids = itertools.count(1)
        self._send_lock = asyncio.Lock()
        # Karada only speaks to the mod once it has been welcomed (announce_state): the mod does not
        # listen before that, and a frame ahead of the welcome is one the handshake does not expect.
        self._welcomed = False
        self._karada_on = False
        self._catch_up: Dict[str, Any] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        # When the player's last chat arrived and has not been answered yet (for the latency log).
        self._chat_waiting_since: float | None = None
        self._emotes: list[str] = []
        self.last_error = None
        #: The session id the mod was welcomed with (what its ``hello.resume`` must name to pick the session up
        #: again), and whether the socket dropped WITHOUT a goodbye: the Vessel then waits out its disconnect grace
        #: instead of ending the session, so a room change or a blip can resume.
        self.session_token: str | None = None
        self.paused = False
        self._idle_ready_at: float | None = None
        self._attached_at: float | None = None
        # Where the body was at the last probe / walk (exploration measures a leg from it).
        self._explore_pos: Vec | None = None
        self._journal: "collections.deque[tuple[float, str]]" = collections.deque(
            maxlen=JOURNAL_MAX
        )
        # What her body is doing, from the mod's ``state`` frames (``extra.body``): the idle beat is not asked while
        # an action still plays, and is asked early enough that its answer lands as the body is done. A mod that does
        # not say counts as settled. ``_act_starts``: when each verb she chose began (``time.monotonic()``).
        self._body_settled = True
        self._busy_since: float | None = None
        self._settled_since = 0.0
        self._last_verb = ""
        self._act_starts: "collections.deque[float]" = collections.deque(maxlen=32)

    # ------------------------------------------------------------------ plumbing

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _emit_event(self, event: Dict[str, Any]) -> None:
        if self._emit is None:
            return
        try:
            await self._emit({"environment": c.ENVIRONMENT, **event})
        except Exception as exc:  # noqa: BLE001 - one lost event must not end the read loop
            self.ctx.log.warning(f"failed to dispatch event: {exc}")

    # ------------------------------------------------------------------ socket ownership

    def attach(self, conn: str, hello: Dict[str, Any]) -> None:
        """Adopt the mod's socket. Called BEFORE the Vessel is asked to let her in."""
        self._conn = conn
        self._hello = dict(hello or {})
        # A hold does not survive a new socket (the mod starts empty-handed): she let go of it.
        self._note_hands("")
        self._state = {}
        self._body_settled = True
        self._busy_since = None
        self.last_error = None
        self.changed()

    def owns(self, conn: str | None) -> bool:
        """Is ``conn`` the socket this connector is attached to? (An old socket's end must not touch a new one.)"""
        return conn is not None and conn == self._conn

    @property
    def conn(self) -> str | None:
        return self._conn

    def pause(self) -> None:
        """The socket dropped without a goodbye: let go of it but keep the session (see ``paused``)."""
        self.paused = True
        self.cancel_explore("the rift dropped", silent=True)
        self.detach()
        self.ctx.log.info(
            f"socket lost: the session {self.session_token} waits for the mod to come back"
        )

    def detach(self) -> None:
        """Forget the socket and fail every action still waiting for an answer."""
        self._welcomed = False
        self._conn = None
        self._connected = False
        for future in list(self._pending.values()):
            if not future.done():
                future.set_result(ActionResult(ok=False, detail="rift_closed"))
        self._pending.clear()
        self._spawn(self._leave_karada())
        self.changed()

    @property
    def is_connected(self) -> bool:
        return bool(self._connected and self._conn is not None)

    def declared_verbs(self) -> frozenset[str]:
        """The verbs the mod said it can carry out (``hello.verbs``), within what this connector knows."""
        raw = self._hello.get("verbs")
        if isinstance(raw, list):
            return frozenset(str(v) for v in raw) & (
                c.CORE_VERBS | frozenset(c.WORLD_VERBS)
            )
        return DEFAULT_DECLARED

    @property
    def core_verbs(self) -> frozenset[str]:
        """Core verbs she is shown: only those the mod can do. Nothing she cannot do is offered."""
        return c.CORE_VERBS & self.declared_verbs()

    def mod_supports(self, verb: str) -> bool:
        """Did the mod declare ``verb`` (also the INTERNAL ones, which ``declared_verbs`` leaves out)?"""
        raw = self._hello.get("verbs")
        return isinstance(raw, list) and verb in raw

    # ------------------------------------------------------------------ lifecycle

    async def connect(self, settings: Dict[str, Any], emit: Any) -> bool:
        self._emit = emit
        if self._conn is None and self.paused:
            # The Vessel's reconnect sweep asks every few seconds: the mod's own hello is the way back in.
            self.ctx.log.debug("paused: waiting for the mod to resume")
            return False
        if self._conn is None:
            self.last_error = (
                "the RetroXR rift is closed: switch on the Synthetic Heart Rift "
                "Summoner in the room to open it"
            )
            self.ctx.log.info("connect refused: no socket attached")
            return False
        self._connected = True
        self.paused = False
        self._idle_ready_at = None
        self._attached_at = time.monotonic()
        await self._join_karada()
        self.ctx.log.info(
            f"embodied (room={self._hello.get('room')!r}, caps={self._hello.get('capabilities')})"
        )
        self.changed()
        return True

    async def disconnect(self) -> None:
        self.paused = False
        self.session_token = None
        self._journal.clear()
        self._idle_ready_at = None
        self.reset_exploration()
        conn = self._conn
        self.detach()
        self._emit = None
        if conn is not None:
            try:
                await self.ctx.web.ws_close(conn)
            except Exception as exc:  # noqa: BLE001
                self.ctx.log.debug(f"close on disconnect: {exc}")
        self.ctx.log.info("disconnected")

    def get_world_identity(self) -> str | None:
        """One scope for the whole house: ``vessel/retroxr``.

        It was per room, which cut her chat (and a session resumed after a room change) off from the room she
        came from. The room is a thing she is told about, not who she is talking in front of.
        """
        return None

    async def send_frame(self, frame: Dict[str, Any]) -> bool:
        """Send one JSON frame to the mod. False when the rift is not open or the send failed."""
        conn = self._conn
        if conn is None or not self._connected:
            return False
        try:
            async with self._send_lock:
                return bool(await self.ctx.web.ws_send(conn, json.dumps(frame)))
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.warning(f"send failed ({frame.get('type')}): {exc}")
            return False

    # ------------------------------------------------------------------ Karada: her states, voice and face follow the avatar

    async def _join_karada(self) -> None:
        """Become a Karada transport: everything Karada says from now on reaches the mod (once welcomed)."""
        try:
            self._catch_up = await self.ctx.karada.subscribe()
            self._karada_on = True
            # She is being introduced into the room: Karada's presence says so until the mod
            # reports that she has stepped out (the `summoned` event) or the rift closes.
            await self.ctx.karada.set_presence("summon")
            self.ctx.log.info("registered as a Karada transport")
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.warning(f"could not register with Karada: {exc}")

    async def _leave_karada(self) -> None:
        if not self._karada_on:
            return
        self._karada_on = False
        try:
            await self.ctx.karada.unsubscribe()
            await self.ctx.karada.set_presence(None)
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.debug(f"karada unregister: {exc}")

    async def karada_frame(self, kind: str, payload: Dict[str, Any]) -> None:
        """A frame Karada broadcast: the mod follows it (after the welcome)."""
        if self._welcomed and self.is_connected:
            await self.send_frame(
                {"type": "karada", "kind": kind, "payload": dict(payload or {})}
            )

    async def announce_state(self) -> None:
        """Tell the mod what she is doing right now, not only what changes next. Called AFTER the welcome:
        the mod only listens for Karada once it has been welcomed."""
        self._welcomed = True
        try:
            current = self._catch_up.get("animation")
            if isinstance(current, dict) and current.get("state"):
                await self.karada_frame(
                    "animation",
                    {"type": "avatar_animation", "state": current.get("state")},
                )
            presence = self._catch_up.get("presence")
            if presence:
                await self.karada_frame(
                    "presence", {"type": "avatar_presence", "state": presence}
                )
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.debug(f"announce_state: {exc}")

    async def _release_summon(self) -> None:
        """She has arrived (or the rift closed): she is no longer being introduced."""
        if self._idle_ready_at is None and self.is_connected:
            self._idle_ready_at = time.monotonic()
            self.ctx.log.info("she is out and ready to be asked what she wants to do")
            self.changed()
        try:
            await self.ctx.karada.set_presence(None)
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.debug(f"release summon: {exc}")

    # ------------------------------------------------------------------ voice: in RetroXR she speaks as well as writes

    async def _speak(
        self, text: str, first_ready: "asyncio.Event | None" = None
    ) -> None:
        """Speak ``text``, sentence by sentence: the first clip is played the moment it is ready while the next one
        is made behind it, the clips are paced by their own length and the mod plays them in order (each one comes
        back to the mod as a Karada frame). The text of the ``say`` waits for ``first_ready`` so that what is written
        and what is heard appear together. Fully fail-safe: no voice engine means the line stays text.
        """
        try:
            pieces = c.split_sentences(text) or [text]

            async def make(piece: str) -> Path | None:
                try:
                    return await self.ctx.voice.synthesize(piece)
                except Exception as exc:  # noqa: BLE001
                    self.ctx.log.warning(f"synthesizing a sentence failed: {exc}")
                    return None

            started = time.monotonic()
            nxt: "asyncio.Task[Path | None] | None" = asyncio.ensure_future(
                make(pieces[0])
            )
            for i, piece in enumerate(pieces):
                assert nxt is not None
                clip = await nxt
                nxt = (
                    asyncio.ensure_future(make(pieces[i + 1]))
                    if i + 1 < len(pieces)
                    else None
                )
                if clip is None:
                    self.ctx.log.debug(f"no voice for sentence {i + 1}/{len(pieces)}")
                    continue
                seconds = wav_seconds(clip)
                delivered = await self.ctx.voice.play(clip, text=piece)
                if delivered and i == 0:
                    self.ctx.log.info(
                        f"first sentence of {len(pieces)} on its way after {time.monotonic() - started:.1f}s"
                    )
                if i == 0 and first_ready is not None:
                    first_ready.set()
                if nxt is not None and seconds:
                    await asyncio.sleep(
                        seconds
                    )  # the next clip is already being made behind this one
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.warning(f"speaking failed: {exc}")
        finally:
            if first_ready is not None:
                first_ready.set()

    # ------------------------------------------------------------------ the idle beat: what is around her

    def idle_ready_since(self) -> float | None:
        """When she was out of the capsule and could be asked what she wants (``time.monotonic()``), else ``None``."""
        if not self.is_connected or not self._state:
            return None
        if self._idle_ready_at is not None:
            return self._idle_ready_at
        if (
            self._attached_at is not None
            and time.monotonic() - self._attached_at >= RESUME_READY_SEC
        ):
            # No ``out`` frame came (a resumed session, an older mod): count from when the mod attached.
            return self._attached_at + RESUME_READY_SEC
        return None

    def idle_journal(self) -> "list[tuple[float, str]]":
        return list(self._journal)

    def idle_settled_since(self) -> float:
        """When her body was last done with what it was doing (``time.monotonic()``; 0.0: not known)."""
        return self._settled_since

    def idle_act_starts(self) -> "list[float]":
        """When each verb she chose began (``time.monotonic()``), newest last: the idle beat times its first verb."""
        return list(self._act_starts)

    def body_state(self) -> dict[str, Any] | None:
        return {
            "settled": self._body_settled,
            "busy_since": self._busy_since,
            "last_verb": self._last_verb or "none",
        }

    def _note_hands(self, holding: str) -> None:
        """Compare what she holds now with what the last state said: a hold that ended starts the "just let go" cue."""
        before = str((self._state or {}).get("holding") or "")
        if before and holding != before:
            self._let_go, self._let_go_at = before, time.monotonic()
        elif holding:
            # Holding again (the same or something else): the old cue is over.
            self._let_go, self._let_go_at = "", None

    def _note_body_state(self, state: Dict[str, Any]) -> None:
        """Read ``state.extra.body`` (``settled``): when she was busy and for how long, and when she was done."""
        extra = state.get("extra")
        body = extra.get("body") if isinstance(extra, dict) else None
        if not isinstance(body, dict) or "settled" not in body:
            # A mod that does not say: never hold a beat for a body we cannot see.
            self._body_settled = True
            self._busy_since = None
            return
        settled = bool(body.get("settled"))
        now = time.monotonic()
        if settled and not self._body_settled:
            if self._busy_since is not None:
                self._spawn(
                    self._report_busy(now - self._busy_since, self._last_verb or "none")
                )
            self._busy_since = None
            self._settled_since = now
        elif not settled and self._body_settled:
            self._busy_since = now
        self._body_settled = settled

    async def _report_busy(self, seconds: float, verb: str) -> None:
        try:
            await self.ctx.vessels.busy(c.ENVIRONMENT, seconds, verb)
        except Exception as exc:  # noqa: BLE001 - a statistic is never worth an error
            self.ctx.log.debug(f"busy not recorded: {exc}")

    def describe_surroundings(self) -> str | None:
        """What she can see around her, in words, for "what do you want to do?"."""
        if not self.is_connected:
            return None
        if not self._state:
            # Her eyes have reported nothing yet: "you cannot see the player, there is nothing near you" would be a
            # lie told to the model, so there is nothing to ask about.
            return None
        age = None if self._let_go_at is None else time.monotonic() - self._let_go_at
        return c.describe_surroundings(self._state, self._let_go, age, self._emotes)

    # ------------------------------------------------------------------ inbound frames

    async def handle_frame(self, msg: Dict[str, Any]) -> None:
        """Dispatch one frame received from the mod."""
        kind = str(msg.get("type") or "")
        if kind == "action_result":
            future = self._pending.pop(int(msg.get("id") or 0), None)
            answer_data = msg.get("data")
            if future is not None and not future.done():
                future.set_result(
                    ActionResult(
                        ok=bool(msg.get("ok")),
                        detail=msg.get("detail") or None,
                        data=answer_data if isinstance(answer_data, dict) else {},
                    )
                )
            return
        if kind == "state":
            state = msg.get("state")
            if isinstance(state, dict):
                self._note_hands(str(state.get("holding") or ""))
                self._state = state
                self._note_body_state(state)
                self.changed()
            return
        if kind == "event":
            await self._dispatch_event(msg)
            return
        if kind == "out":
            # They have stepped out of the Summoner: the introduction is over (the first prompt went at the welcome).
            await self._release_summon()
            return
        if kind == "forget":
            # The pod's menu: clear what has been said. The mod clears its own log; this is the Vessel's.
            try:
                ok = await self.ctx.vessels.forget_chat(c.ENVIRONMENT)
            except Exception as exc:  # noqa: BLE001
                self.ctx.log.warning(f"forgetting the chat failed: {exc}")
                ok = False
            self.ctx.log.info(
                f"the player asked her to forget the chat: {'done' if ok else 'nothing to clear'}"
            )
            await self.send_frame({"type": "forgotten", "ok": ok})
            return
        if kind == "audio":
            # Transcribing takes a while: never inside the read loop, or the socket stops being read.
            self._spawn(self._hear(msg))
            return
        self.ctx.log.debug(f"ignored frame type {kind!r}")

    async def _hear(self, msg: Dict[str, Any]) -> None:
        """The player spoke to her: a clip from the mod becomes a normal ``chat`` event.

        The hearing engine reads it (whichever the player chose); the text then travels exactly as typed text does,
        so salience, priority and history treat both alike. The mod is told the transcript (to show it in the chat
        page) or why there is none, so a press on the mic is never answered with silence.
        """
        clip_id = msg.get("id")

        async def answer(ok: bool, text: str = "", reason: str = "") -> None:
            await self.send_frame(
                {
                    "type": "transcript",
                    "id": clip_id,
                    "ok": ok,
                    "text": text,
                    "reason": reason,
                }
            )

        fmt = str(msg.get("format") or "wav").lower()
        mime = c.AUDIO_MIME.get(fmt)
        raw = msg.get("data")
        if mime is None or not isinstance(raw, str) or not raw:
            self.ctx.log.warning(
                f"audio clip {clip_id!r} refused: format={fmt!r}, data={'yes' if raw else 'no'}"
            )
            await answer(False, reason="bad_clip")
            return
        try:
            audio = base64.b64decode(raw, validate=False)
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.warning(f"audio clip {clip_id!r} is not base64: {exc}")
            await answer(False, reason="bad_clip")
            return
        if not audio or len(audio) > c.MAX_AUDIO_BYTES:
            self.ctx.log.warning(
                f"audio clip {clip_id!r} refused: {len(audio)} bytes (max {c.MAX_AUDIO_BYTES})"
            )
            await answer(False, reason="too_long" if audio else "bad_clip")
            return

        path = self.ctx.inbox_path(f"clip.{fmt}")
        try:
            path.write_bytes(audio)
            started = time.monotonic()
            heard = await self.ctx.voice.transcribe(path, mime)
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.warning(f"audio clip {clip_id!r}: transcription failed: {exc}")
            await answer(False, reason="stt_failed")
            return
        finally:
            try:
                path.unlink()
            except OSError:
                pass
        text = str((heard or {}).get("text") or "").strip()
        self.ctx.log.info(
            f"clip {clip_id!r}: {len(audio)} bytes -> {len(text)} chars in {time.monotonic() - started:.1f}s"
        )
        if heard is None:
            await answer(False, reason="no_stt")
            return
        if not text:
            await answer(False, reason="nothing_heard")
            return

        actor = str(msg.get("actor") or "player")
        await answer(True, text=text)
        await self._dispatch_event(
            {
                "event_type": "chat",
                "summary": f"{actor}: {text}",
                "actor": actor,
                "salience": 1.0,
                "data": {"message": text, "addressed": True, "via": "voice"},
            }
        )

    async def _dispatch_event(self, raw: Dict[str, Any]) -> None:
        event_type = str(raw.get("event_type") or "")
        if event_type == "chat" and raw.get("actor"):
            # A person talking to her ends a walk at its next safe point: they are the next prompt, not the walk's end.
            self.cancel_explore("the player spoke", silent=True)
            self._chat_waiting_since = time.monotonic()
            self.ctx.log.info("player chat in")
        if event_type.endswith("_done") or event_type == "follow_lost":
            # A routine she started has ended (search/explore/watch/bring...), or she lost the player she was following:
            # that is part of what she did.
            self._note(str(raw.get("summary") or event_type))
        if event_type == "summoned" and not self._hello.get("early_summon"):
            # A mod that sends the first prompt EARLY (``hello.early_summon``) says when they are out with an ``out``
            # frame; an older one has no such frame, so its ``summoned`` event, sent once they are out, ends it.
            await self._release_summon()
        raw_data = raw.get("data")
        data: Dict[str, Any] = dict(raw_data) if isinstance(raw_data, dict) else {}
        # A picture from her eyes (the mod sends a JPEG as base64): it travels as an attachment, the shape
        # every interface's attachments take, so the model can read it with this turn.
        image = data.pop("image_jpeg_b64", None)
        if isinstance(image, str) and image:
            data["attachments"] = [
                {
                    "mime_type": "image/jpeg",
                    "data": image,
                    "filename": "what_she_saw.jpg",
                }
            ]
        await self._emit_event(
            {
                "event_type": event_type or "event",
                "summary": str(raw.get("summary") or ""),
                "actor": raw.get("actor"),
                "salience": raw.get("salience"),
                "data": data,
            }
        )

    # ------------------------------------------------------------------ actions

    async def act(self, action: str, payload: Dict[str, Any]) -> ActionResult:
        if str(action or "") != "status":
            self._act_starts.append(time.monotonic())
            self._last_verb = str(action or "")
            self.changed()
        result = await self._act(action, payload)
        self._journal_action(str(action or ""), payload, result)
        return result

    def _note(self, text: str) -> None:
        """Remember one thing she did (or that happened to her routine) for the idle prompt."""
        text = " ".join(str(text or "").split())
        if text:
            self._journal.append((time.monotonic(), text[:JOURNAL_TEXT_MAX]))
            self.changed()

    def _journal_action(
        self, verb: str, payload: Dict[str, Any] | None, result: ActionResult
    ) -> None:
        line = c.journal_line(verb, payload, result.ok, result.detail)
        if line:
            self._note(line)

    async def _act_goal(
        self, verb: str, payload: Dict[str, Any] | None
    ) -> ActionResult:
        """``set_goal`` / ``update_goal``: what she wants, kept in the Goals component (never sent to the mod)."""
        payload = payload if isinstance(payload, dict) else {}
        goals = self.ctx.goals
        try:
            if verb == "set_goal":
                description = ""
                for key in (
                    "description",
                    "goal",
                    "goal_text",
                    "objective",
                    "intention",
                ):
                    if isinstance(payload.get(key), str) and payload[key].strip():
                        description = payload[key].strip()
                        break
                if not description:
                    self.ctx.log.warning(
                        f"set_goal refused: no description in {sorted(payload)}"
                    )
                    return ActionResult(
                        ok=False, detail="set_goal requires a free-text description"
                    )
                result = await goals.add(
                    c.ENVIRONMENT,
                    description,
                    note=payload.get("note"),
                    session_id=self.session_token,
                )
            else:
                result = await self._update_goal(payload)
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.warning(f"{verb} failed: {exc}")
            return ActionResult(ok=False, detail=f"goals_unavailable: {exc}")
        ok = result.get("status") == "ok"
        self.ctx.log.info(
            f"{verb} -> {'ok' if ok else 'refused'} ({result.get('message') or ''})"
        )
        return ActionResult(
            ok=ok,
            detail=result.get("message") or ("goal updated" if ok else "refused"),
            data=result,
        )

    async def _update_goal(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """A note on how the aim is going, and/or that it is done or let go: one Goals call each."""
        goals = self.ctx.goals
        note, status = payload.get("note"), payload.get("status")
        result: Dict[str, Any] = {"status": "ok", "message": "nothing to update"}
        if status in ("done", "abandoned"):
            call = goals.complete if status == "done" else goals.abandon
            return dict(await call(c.ENVIRONMENT, note=note))
        if note:
            result = dict(await goals.note(c.ENVIRONMENT, str(note)))
        return result

    async def idle_intention(self) -> Dict[str, Any] | None:
        """The aim she set herself and has not finished, for the idle prompt (``None`` when she has none)."""
        try:
            return await self.ctx.goals.active(c.ENVIRONMENT)
        except Exception as exc:  # noqa: BLE001
            self.ctx.log.debug(f"idle_intention unavailable: {exc}")
            return None

    async def _act(self, action: str, payload: Dict[str, Any]) -> ActionResult:
        verb = str(action or "")
        if verb == "explore":
            if not self.is_connected:
                return ActionResult(ok=False, detail="rift_closed")
            started = self.start_explore(payload)
            return ActionResult(
                ok=bool(started["ok"]), detail=started["detail"], data=started["data"]
            )
        if verb in c.LOCAL_VERBS:
            return await self._act_goal(verb, payload)
        if verb not in c.CORE_VERBS and verb not in c.WORLD_VERBS:
            # The body never plays: nothing outside the declared verbs reaches the room.
            self.ctx.log.warning(f"refused unknown verb {verb!r}")
            return ActionResult(ok=False, detail=f"unknown_verb: {verb}")
        if not self.is_connected:
            return ActionResult(ok=False, detail="rift_closed")
        if verb not in self.declared_verbs():
            # Known, but this mod cannot do it: say so instead of letting the mod fail it.
            self.ctx.log.warning(f"refused {verb!r}: the mod did not declare it")
            return ActionResult(ok=False, detail=f"not_available: {verb}")

        if (
            verb in ("hand_over", "bring")
            and isinstance(payload, dict)
            and "say" in payload
        ):
            # She speaks AS she does it: the words are hers (the model's), spoken through the same path as a ``say``
            # of its own, while the body goes about the action. Nothing of it is sent to the mod.
            payload = dict(payload)
            spoken_with = str(payload.pop("say") or "").strip()
            if spoken_with and "say" in self.declared_verbs():
                self._spawn(self.act("say", {"text": spoken_with}))

        if verb == "say":
            if self._chat_waiting_since is not None:
                self.ctx.log.info(
                    f"answered the player after {time.monotonic() - self._chat_waiting_since:.1f}s"
                )
                self._chat_waiting_since = None
            # In RetroXR she speaks as well as writes, always: the text is the caption of the voice.
            payload = dict(payload or {})
            payload["audio"] = True
            spoken = str(payload.get("text") or "").strip()
            if spoken:
                # The text waits for the first sentence of the voice (a few seconds at most), so that what is
                # written and what is heard arrive together instead of the voice trailing the text.
                first_ready = asyncio.Event()
                held = time.monotonic()
                self._spawn(self._speak(spoken, first_ready))
                try:
                    await asyncio.wait_for(first_ready.wait(), timeout=SAY_HOLD_SEC)
                except asyncio.TimeoutError:
                    self.ctx.log.warning(
                        f"the voice was not ready in {SAY_HOLD_SEC:.0f}s: the text goes first"
                    )
                else:
                    self.ctx.log.info(
                        f"the text was held {time.monotonic() - held:.1f}s for its voice"
                    )
                # The caption is what is said: no [em_*] tags in a speech bubble or the chat page.
                payload["text"] = c.strip_expression_tags(spoken) or spoken

        return await self._roundtrip(verb, payload)

    async def _roundtrip(
        self, verb: str, payload: Dict[str, Any] | None, timeout: float | None = None
    ) -> ActionResult:
        """Send one action frame to the mod and wait for its answer. (How it went is recorded by the Core.)"""
        if not self.is_connected:
            return ActionResult(ok=False, detail="rift_closed")
        action_id = next(self._ids)
        future: asyncio.Future[ActionResult] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[action_id] = future
        sent = await self.send_frame(
            {
                "type": "action",
                "id": action_id,
                "action": verb,
                "payload": dict(payload or {}),
            }
        )
        if not sent:
            self._pending.pop(action_id, None)
            self._connected = False
            self.last_error = "lost the RetroXR socket"
            self.ctx.log.warning(f"send failed for {verb!r}")
            self.changed()
            return ActionResult(ok=False, detail="rift_closed")
        if timeout is None:
            timeout = (
                LONG_ACTION_TIMEOUT_SEC if verb in LONG_VERBS else ACTION_TIMEOUT_SEC
            )
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(action_id, None)
            self.ctx.log.warning(f"{verb!r} not answered in {timeout:.0f}s")
            return ActionResult(ok=False, detail="timeout")

    # ------------------------------------------------------------------ exploration: what the Core asks of a body

    def _body_position(self) -> Vec | None:
        return as_vec((self._state or {}).get("position"))

    async def explore_probe(self, viewpoints: Any, max_candidates: int) -> Probe | None:
        if not self.is_connected:
            return None
        here = self._body_position()
        if not self.mod_supports("survey"):
            if here is None:
                return None
            self._explore_pos = here
            # Blind: the mod cannot say what can be walked to, so the Core makes places up and a failed walk marks them.
            return Probe(position=here, heading=None, candidates=None)
        res = await self._roundtrip(
            "survey",
            {"viewpoints": [list(v) for v in viewpoints], "max": int(max_candidates)},
            timeout=ACTION_TIMEOUT_SEC,
        )
        if not res.ok:
            self.ctx.log.warning(f"survey failed: {res.detail}")
            return None
        d = res.data or {}
        position = as_vec(d.get("position")) or here
        if position is None:
            return None
        self._explore_pos = position
        cands, pois, hazards = [], [], []
        for item in d.get("candidates") or []:
            p = as_vec(item.get("pos")) if isinstance(item, dict) else None
            if p is not None:
                cands.append(
                    Candidate(
                        pos=p,
                        cost=float(item.get("cost") or 0.0),
                        seen=bool(item.get("seen")),
                    )
                )
        for item in d.get("pois") or []:
            p = as_vec(item.get("pos")) if isinstance(item, dict) else None
            if p is not None and item.get("name"):
                pois.append(
                    Candidate(
                        pos=p,
                        cost=float(item.get("cost") or 0.0),
                        seen=bool(item.get("seen")),
                        kind="poi",
                        name=str(item["name"]),
                        area=item.get("area"),
                    )
                )
        for item in d.get("hazards") or []:
            p = as_vec(item.get("pos")) if isinstance(item, dict) else None
            if p is not None:
                hazards.append(
                    Hazard(
                        pos=p,
                        radius=float(item.get("radius") or 0.8),
                        kind=str(item.get("kind") or "obstacle"),
                    )
                )
        heading = d.get("heading")
        return Probe(
            position=position,
            heading=float(heading) if isinstance(heading, (int, float)) else None,
            candidates=cands,
            pois=pois,
            hazards=hazards,
        )

    async def explore_walk(self, pos: Any, timeout: float) -> WalkResult:
        before = self._explore_pos or self._body_position()
        res = await self._roundtrip(
            "move",
            {"x": pos[0], "y": pos[1], "z": pos[2], "free": True},
            timeout=max(10.0, float(timeout) + 5.0),
        )
        after = as_vec((res.data or {}).get("position"))
        moved = (
            flat_dist(before, after)
            if before is not None and after is not None
            else 0.0
        )
        if after is not None:
            self._explore_pos = after
        return WalkResult(
            ok=bool(res.ok), detail=str(res.detail or ""), position=after, moved=moved
        )

    async def explore_look(self, seconds: float) -> LookResult:
        if not self.mod_supports("look_around"):
            await self.explore_sleep(min(float(seconds), 6.0))
            return LookResult(saw=[])
        res = await self._roundtrip(
            "look_around", {"seconds": float(seconds)}, timeout=float(seconds) + 25.0
        )
        saw = []
        for item in (res.data or {}).get("saw") or []:
            if isinstance(item, dict) and item.get("name"):
                saw.append({"name": str(item["name"]), "area": item.get("area")})
        return LookResult(saw=saw)

    async def explore_study(self, poi: Candidate) -> bool:
        # A look, not an `inspect`: that one now walks up to a thing and picks it up as a routine of its own, which would
        # fight the walk this is a stop of.
        if not self.mod_supports("look_at") or not poi.name:
            return True
        res = await self._roundtrip("look_at", {"target": poi.name})
        return bool(res.ok)

    async def explore_halt(self) -> None:
        if self.is_connected and self.mod_supports("stop"):
            await self._roundtrip("stop", {}, timeout=5.0)

    # ------------------------------------------------------------------ world state and capabilities

    async def get_world_state(self) -> dict[str, Any] | None:
        if not self.is_connected:
            return None
        st = self._state or {}
        extra = dict(st.get("extra") or {})
        extra.setdefault("room", self._hello.get("room"))
        return {
            "environment": c.ENVIRONMENT,
            "health": None,
            "position": st.get("position"),
            "possible_actions": sorted(self.declared_verbs()),
            "flags": {
                "connected": True,
                "holding": st.get("holding"),
                "following": bool((st.get("extra") or {}).get("following")),
            },
            "extra": extra,
        }

    def get_world_actions(self) -> Dict[str, Dict[str, Any]]:
        declared = self.declared_verbs()
        actions = {
            verb: dict(schema)
            for verb, schema in c.WORLD_VERBS.items()
            if verb in declared
        }
        actions.update({verb: dict(schema) for verb, schema in c.LOCAL_VERBS.items()})
        return actions

    def describe_capabilities(self) -> Dict[str, Any]:
        return {
            "movement": True,
            "chat": True,
            "perception": True,
            "interaction": True,
            "gameplay": False,
            "mod_capabilities": list(self._hello.get("capabilities") or []),
        }

    async def get_embodiment_assets(
        self, wanted_animations: list[str] | None = None
    ) -> Dict[str, Any] | None:
        """What the world is told about her body: the skin, and the animation names the mod asked for. Nothing is
        pushed: the mod fetches the files over ``/skins/...`` itself."""
        wanted = wanted_animations
        if wanted is None:
            wanted = list(self._hello.get("animations") or [])
        body = await self.ctx.vessels.describe_body(c.ENVIRONMENT, wanted)
        try:
            self._emotes = sorted((body or {}).get("animations", {}).keys())
        except Exception:  # noqa: BLE001
            pass
        return body or None
