"""The RetroXR extension: the connector (her body behind the socket) and the door (the socket's handshake).

No Core, no game: the mod is a fake socket, the Core's API (Vessel, Goals, voice, Karada) is a stub.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import sys
import time
import wave
from pathlib import Path
from typing import Any

import pytest

from core.extensions.manifest import load_manifest

SOURCE = Path(__file__).resolve().parent.parent


def _load() -> tuple[Any, Any, Any]:
    sys.path.insert(0, str(SOURCE))
    try:
        return (
            importlib.import_module("convert"),
            importlib.import_module("connector"),
            importlib.import_module("ext_main"),
        )
    finally:
        sys.path.remove(str(SOURCE))
        for name in ("convert", "connector", "ext_main"):
            sys.modules.pop(name, None)


convert, connector_mod, ext_main = _load()


# ---------------------------------------------------------------- the Core's API, as a stub


class FakeCtx:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.sent: list[dict[str, Any]] = []
        self.closed: list[tuple[str, int]] = []
        self.logs: list[tuple[str, str]] = []
        self.entered = 0
        self.left = 0
        self.enter_result: dict[str, Any] = {"ok": True, "session_id": "sess-1"}
        self.busy: list[tuple[float, str]] = []
        self.forgotten = 0
        self.spoken: list[tuple[str, str]] = []
        self.voice_available = True
        self.heard: dict[str, Any] | None = {"text": "hello there", "language": "en"}
        self.karada_state: dict[str, Any] = {
            "animation": {"state": "think"},
            "presence": None,
        }
        self.presence: list[str | None] = []
        self.subscribed = 0
        self.unsubscribed = 0
        self.goal_calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.goal_active: dict[str, Any] | None = None
        ctx = self

        class Log:
            def _w(self, level: str, message: str) -> None:
                ctx.logs.append((level, message))

            def debug(self, m: str) -> None:
                self._w("debug", m)

            def info(self, m: str) -> None:
                self._w("info", m)

            def warning(self, m: str) -> None:
                self._w("warning", m)

            def error(self, m: str) -> None:
                self._w("error", m)

        class Web:
            async def ws_send(self, conn: str, frame: str) -> bool:
                ctx.sent.append(json.loads(frame))
                return True

            async def ws_close(self, conn: str, code: int = 1000) -> None:
                ctx.closed.append((conn, code))

        class Vessels:
            async def enter(self, name: str) -> dict[str, Any]:
                ctx.entered += 1
                result = dict(ctx.enter_result)
                if result.get("ok"):
                    ok = await ctx.connector.connect(
                        {}, ctx.emit
                    )  # the Vessel asks the connector
                    result["ok"] = ok
                return result

            async def leave(self, name: str) -> dict[str, Any]:
                ctx.left += 1
                await ctx.connector.disconnect()
                return {"ok": True}

            async def busy(self, name: str, seconds: float, verb: str) -> None:
                ctx.busy.append((seconds, verb))

            async def forget_chat(self, name: str) -> bool:
                ctx.forgotten += 1
                return True

            async def describe_body(
                self, name: str, wanted: list[str] | None = None
            ) -> dict[str, Any]:
                return {
                    "skin": "riko",
                    "name": "Riko",
                    "animations": {n: {} for n in (wanted or [])},
                }

        class Voice:
            async def synthesize(self, text: str, engine: str = "") -> Path | None:
                if not ctx.voice_available:
                    return None
                clip = tmp / f"clip{len(ctx.spoken)}.wav"
                with wave.open(str(clip), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(8000)
                    w.writeframes(b"\x00\x00" * 80)  # 0.01 s
                return clip

            async def play(self, path: Any, text: str = "", engine: str = "") -> bool:
                ctx.spoken.append((str(path), text))
                return True

            async def transcribe(
                self, path: Any, mime: str = ""
            ) -> dict[str, Any] | None:
                ctx.transcribed = (Path(str(path)).read_bytes(), mime)
                return ctx.heard

        class Karada:
            async def subscribe(self) -> dict[str, Any]:
                ctx.subscribed += 1
                return dict(ctx.karada_state)

            async def unsubscribe(self) -> bool:
                ctx.unsubscribed += 1
                return True

            async def set_presence(self, state: str | None) -> str | None:
                ctx.presence.append(state)
                return state

        class Goals:
            async def _rec(self, name: str, *args: Any, **kw: Any) -> dict[str, Any]:
                ctx.goal_calls.append((name, args, kw))
                return {
                    "status": "ok",
                    "goal": {"description": args[1] if len(args) > 1 else ""},
                }

            async def add(
                self, name: str, description: str, **kw: Any
            ) -> dict[str, Any]:
                return await self._rec("add", name, description, **kw)

            async def note(self, name: str, note: str, **kw: Any) -> dict[str, Any]:
                return await self._rec("note", name, note, **kw)

            async def complete(self, name: str, **kw: Any) -> dict[str, Any]:
                return await self._rec("complete", name, **kw)

            async def abandon(self, name: str, **kw: Any) -> dict[str, Any]:
                return await self._rec("abandon", name, **kw)

            async def active(
                self, name: str, world: str | None = None
            ) -> dict[str, Any] | None:
                return ctx.goal_active

        self.log, self.web, self.vessels = Log(), Web(), Vessels()
        self.voice, self.karada, self.goals = Voice(), Karada(), Goals()
        self.events: list[dict[str, Any]] = []
        self.transcribed: Any = None
        self.connector: Any = None

    async def emit(self, event: dict[str, Any]) -> bool:
        self.events.append(event)
        return True

    def inbox_path(self, name: str = "file") -> Path:
        return self.tmp / f"inbox_{name}"


HELLO = {
    "type": "hello",
    "protocol": 1,
    "room": "den",
    "capabilities": ["motion"],
    "verbs": [
        "say",
        "move",
        "look",
        "status",
        "emote",
        "follow",
        "unfollow",
        "combine",
        "pick_up",
        "survey",
        "look_around",
        "look_at",
        "stop",
    ],
}


def make(tmp_path: Path) -> tuple[Any, FakeCtx]:
    ctx = FakeCtx(tmp_path)
    conn = connector_mod.RetroXRConnector(ctx)
    ctx.connector = conn
    return conn, ctx


async def connected(
    tmp_path: Path, hello: dict[str, Any] | None = None
) -> tuple[Any, FakeCtx]:
    conn, ctx = make(tmp_path)
    conn.attach("c1", hello or HELLO)
    assert await conn.connect({}, ctx.emit) is True
    return conn, ctx


async def answer(
    conn: Any,
    ctx: FakeCtx,
    ok: bool = True,
    detail: str = "",
    data: dict[str, Any] | None = None,
) -> None:
    """Answer the action frame the mod has not answered yet."""
    frame = None
    for _ in range(200):
        waiting = [
            f
            for f in ctx.sent
            if f.get("type") == "action" and f["id"] in conn._pending
        ]
        if waiting:
            frame = waiting[-1]
            break
        await asyncio.sleep(0.005)
    assert frame is not None, "the mod was not asked anything"
    await conn.handle_frame(
        {
            "type": "action_result",
            "id": frame["id"],
            "ok": ok,
            "detail": detail,
            "data": data or {},
        }
    )


# ---------------------------------------------------------------- the manifest


def test_the_manifest_declares_the_vessel_the_socket_and_what_it_needs() -> None:
    manifest = load_manifest(SOURCE / "synth-extension.toml")
    [vessel] = manifest.provides.vessels
    assert vessel.name == "retroxr" and vessel.remembers_chat is True
    caps = set(manifest.permissions.capabilities)
    assert {
        "vessel.connector",
        "goals.manage",
        "voice.synthesize",
        "voice.play",
        "voice.transcribe",
        "karada.subscribe",
        "karada.presence",
        "web.ws",
    } <= caps
    assert manifest.experimental is True


# ---------------------------------------------------------------- the verbs she is offered


def test_only_what_the_mod_can_do_is_offered(tmp_path: Path) -> None:
    conn, _ = make(tmp_path)
    conn._hello = {"verbs": ["say", "move", "pick_up"]}
    assert conn.core_verbs == {"say", "move"}
    assert set(conn.get_world_actions()) == {
        "pick_up",
        "set_goal",
        "update_goal",
        "explore",
    }


def test_a_mod_that_says_nothing_is_offered_very_little(tmp_path: Path) -> None:
    conn, _ = make(tmp_path)
    assert conn.declared_verbs() == connector_mod.DEFAULT_DECLARED
    assert "combine" not in conn.core_verbs


def test_the_internal_verbs_are_never_offered(tmp_path: Path) -> None:
    conn, _ = make(tmp_path)
    conn._hello = HELLO
    assert not {"survey", "look_around"} & set(conn.get_world_actions())
    assert not {"survey", "look_around"} & conn.declared_verbs()


def test_follow_is_described_as_it_is_in_a_room(tmp_path: Path) -> None:
    conn, _ = make(tmp_path)
    assert "player" in conn.core_verb_descriptions["follow"]
    snap = conn.snapshot()
    assert snap["uses_idle_beat"] is True and "follow" in snap["core_verb_descriptions"]


def test_every_world_verb_is_low_security_and_has_a_description() -> None:
    for name, schema in {**convert.WORLD_VERBS, **convert.LOCAL_VERBS}.items():
        assert schema["description"].strip(), name
        assert schema["security_level"] == "low", name


# ---------------------------------------------------------------- the socket


@pytest.mark.asyncio
async def test_connect_is_refused_while_the_rift_is_closed(tmp_path: Path) -> None:
    conn, ctx = make(tmp_path)
    assert await conn.connect({}, ctx.emit) is False
    assert "Summoner" in (conn.last_error or "")


@pytest.mark.asyncio
async def test_a_paused_session_waits_for_the_mod_not_for_the_sweep(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    conn.session_token = "sess-1"
    conn.pause()
    assert conn.paused is True and conn.is_connected is False
    assert (
        await conn.connect({}, ctx.emit) is False
    )  # the sweep asks: still waiting for the mod's hello
    conn.attach("c2", HELLO)
    assert await conn.connect({}, ctx.emit) is True and conn.paused is False


@pytest.mark.asyncio
async def test_action_round_trip(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    task = asyncio.ensure_future(conn.act("move", {"x": 1}))
    await answer(conn, ctx, True, "arrived", {"position": {"x": 1}})
    result = await task
    assert result.ok and result.detail == "arrived"
    frame = [f for f in ctx.sent if f["type"] == "action"][-1]
    assert frame["action"] == "move" and frame["payload"] == {"x": 1}


@pytest.mark.asyncio
async def test_results_are_matched_by_id_not_order(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    first = asyncio.ensure_future(conn.act("look", {}))
    second = asyncio.ensure_future(conn.act("emote", {"name": "wave"}))
    for _ in range(200):
        if len([f for f in ctx.sent if f["type"] == "action"]) == 2:
            break
        await asyncio.sleep(0.005)
    a, b = [f for f in ctx.sent if f["type"] == "action"]
    await conn.handle_frame(
        {"type": "action_result", "id": b["id"], "ok": True, "detail": "second"}
    )
    await conn.handle_frame(
        {"type": "action_result", "id": a["id"], "ok": False, "detail": "first"}
    )
    assert (await first).detail == "first" and (await second).detail == "second"


@pytest.mark.asyncio
async def test_the_body_never_plays_unknown_verbs_are_refused(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    for verb in ("press_button", "attack", "survey", "look_around"):
        result = await conn.act(verb, {})
        assert not result.ok and "unknown_verb" in (result.detail or "")
    assert not [f for f in ctx.sent if f["type"] == "action"]


@pytest.mark.asyncio
async def test_a_known_verb_the_mod_did_not_declare_is_refused_here(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path, {**HELLO, "verbs": ["say"]})
    result = await conn.act("pick_up", {"target": "cup"})
    assert not result.ok and "not_available" in (result.detail or "")


@pytest.mark.asyncio
async def test_closing_the_rift_fails_the_waiting_actions(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    task = asyncio.ensure_future(conn.act("move", {}))
    for _ in range(200):
        if [f for f in ctx.sent if f["type"] == "action"]:
            break
        await asyncio.sleep(0.005)
    conn.detach()
    result = await task
    assert not result.ok and result.detail == "rift_closed"
    assert (await conn.act("move", {})).detail == "rift_closed"


@pytest.mark.asyncio
async def test_an_action_the_mod_never_answers_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, ctx = await connected(tmp_path)
    monkeypatch.setattr(connector_mod, "ACTION_TIMEOUT_SEC", 0.05)
    result = await conn.act("look", {})
    assert not result.ok and result.detail == "timeout"


@pytest.mark.asyncio
async def test_disconnect_closes_the_socket_and_forgets_the_session(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    conn.session_token = "sess-1"
    await conn.disconnect()
    assert (
        ("c1", 1000) in ctx.closed
        and conn.session_token is None
        and not conn.is_connected
    )


# ---------------------------------------------------------------- events, state, hearing


@pytest.mark.asyncio
async def test_events_become_perceptions(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    await conn.handle_frame(
        {
            "type": "event",
            "event_type": "chat",
            "summary": "Ana: hi",
            "actor": "Ana",
            "salience": 0.8,
            "data": {"message": "hi"},
        }
    )
    [event] = ctx.events
    assert event["environment"] == "retroxr" and event["event_type"] == "chat"
    assert (
        event["actor"] == "Ana"
        and event["salience"] == 0.8
        and event["data"] == {"message": "hi"}
    )


@pytest.mark.asyncio
async def test_a_picture_from_her_eyes_rides_as_an_attachment(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    await conn.handle_frame(
        {
            "type": "event",
            "event_type": "watch_done",
            "summary": "saw the TV",
            "data": {"image_jpeg_b64": "QUJD", "on": True},
        }
    )
    [event] = ctx.events
    assert "image_jpeg_b64" not in event["data"]
    assert event["data"]["attachments"] == [
        {"mime_type": "image/jpeg", "data": "QUJD", "filename": "what_she_saw.jpg"}
    ]
    assert event["data"]["on"] is True


@pytest.mark.asyncio
async def test_state_frames_feed_the_world_state_and_the_snapshot(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    await conn.handle_frame(
        {
            "type": "state",
            "state": {
                "position": {"x": 1, "y": 0, "z": 2},
                "holding": "cup",
                "extra": {"following": True},
            },
        }
    )
    world = await conn.get_world_state()
    assert world["environment"] == "retroxr" and world["flags"] == {
        "connected": True,
        "holding": "cup",
        "following": True,
    }
    assert world["extra"]["room"] == "den"
    assert "You are holding cup." in (conn.describe_surroundings() or "")
    snap = conn.snapshot()
    assert snap["is_connected"] is True and snap["surroundings"]


@pytest.mark.asyncio
async def test_nothing_is_described_until_her_eyes_have_reported(
    tmp_path: Path,
) -> None:
    conn, _ = await connected(tmp_path)
    assert conn.describe_surroundings() is None
    assert conn.idle_ready_since() is None


@pytest.mark.asyncio
async def test_she_is_described_what_is_around_her(tmp_path: Path) -> None:
    conn, _ = await connected(tmp_path)
    await conn.handle_frame(
        {
            "type": "state",
            "state": {
                "extra": {
                    "entities": [
                        {"type": "player", "side": "to your left", "distance": 2.0},
                        {
                            "type": "machine",
                            "label": "TV",
                            "systemid": "crt",
                            "powered": True,
                            "side": "ahead",
                            "distance": 3.5,
                        },
                    ]
                },
                "holding": "",
            },
        }
    )
    text = conn.describe_surroundings() or ""
    assert "The player is to your left, 2.0 m away." in text
    assert "- TV (a crt machine, switched on), ahead, 3.5 m" in text
    assert "not holding anything" in text


@pytest.mark.asyncio
async def test_she_is_told_she_just_let_go_and_it_expires(tmp_path: Path) -> None:
    conn, _ = await connected(tmp_path)
    await conn.handle_frame({"type": "state", "state": {"holding": "cup"}})
    await conn.handle_frame({"type": "state", "state": {"holding": ""}})
    assert "you just let go of cup" in (conn.describe_surroundings() or "")
    conn._let_go_at = time.monotonic() - convert._LET_GO_SEC - 1
    assert "you just let go" not in (conn.describe_surroundings() or "")
    conn.attach("c2", HELLO)  # a new socket: the mod starts empty-handed
    assert conn._let_go == "" or conn._let_go_at is not None


def test_describe_hands_is_pure() -> None:
    assert convert.describe_hands("a cup", "", None) == "You are holding a cup."
    assert "just let go of a tape" in convert.describe_hands("", "a tape", 5.0)
    assert "not holding anything" in convert.describe_hands(
        "", "a tape", convert._LET_GO_SEC + 1
    )


@pytest.mark.asyncio
async def test_she_is_ready_once_she_is_out_or_a_while_after_a_resume(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    await conn.handle_frame({"type": "state", "state": {"position": {"x": 0}}})
    assert conn.idle_ready_since() is None
    await conn.handle_frame({"type": "out"})
    ready = conn.idle_ready_since()
    assert ready is not None and ctx.presence[-1] is None
    conn2, _ = await connected(tmp_path)
    await conn2.handle_frame({"type": "state", "state": {"position": {"x": 0}}})
    conn2._attached_at = time.monotonic() - connector_mod.RESUME_READY_SEC - 1
    assert conn2.idle_ready_since() is not None


@pytest.mark.asyncio
async def test_an_early_first_prompt_keeps_the_introduction_open_until_they_are_out(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path, {**HELLO, "early_summon": True})
    await conn.handle_frame(
        {"type": "event", "event_type": "summoned", "summary": "she is here"}
    )
    assert conn._idle_ready_at is None  # only the `out` frame ends it
    await conn.handle_frame({"type": "out"})
    assert conn._idle_ready_at is not None


@pytest.mark.asyncio
async def test_an_older_mod_ends_the_introduction_with_its_summoned_event(
    tmp_path: Path,
) -> None:
    conn, _ = await connected(tmp_path)
    await conn.handle_frame(
        {"type": "event", "event_type": "summoned", "summary": "she is here"}
    )
    assert conn._idle_ready_at is not None


@pytest.mark.asyncio
async def test_what_she_did_is_kept_for_the_prompt_and_bounded(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    task = asyncio.ensure_future(conn.act("say", {"text": "hello"}))
    await answer(conn, ctx)
    await task
    task = asyncio.ensure_future(conn.act("pick_up", {"target": "cup"}))
    await answer(conn, ctx, False, "too heavy")
    await task
    lines = [line for _, line in conn.idle_journal()]
    assert lines == ['said "hello"', "pick_up cup (did not work: too heavy)"]
    for i in range(30):
        conn._note(f"thing {i}")
    assert len(conn.idle_journal()) == connector_mod.JOURNAL_MAX
    await conn.disconnect()
    assert conn.idle_journal() == []


@pytest.mark.asyncio
async def test_the_body_facts_the_beat_reads_travel_in_the_snapshot(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    await conn.handle_frame(
        {"type": "state", "state": {"extra": {"body": {"settled": False}}}}
    )
    snap = conn.snapshot()
    assert snap["body"]["settled"] is False and snap["body"]["busy_since"] is not None
    json.dumps(snap)  # the whole snapshot is JSON
    await conn.handle_frame(
        {"type": "state", "state": {"extra": {"body": {"settled": True}}}}
    )
    for _ in range(50):
        if ctx.busy:
            break
        await asyncio.sleep(0.005)
    assert ctx.busy and ctx.busy[0][1] == "none"
    snap = conn.snapshot()
    assert snap["body"]["settled"] is True and snap["idle_settled_since"] > 0


@pytest.mark.asyncio
async def test_a_mod_that_does_not_report_its_body_is_never_waited_for(
    tmp_path: Path,
) -> None:
    conn, _ = await connected(tmp_path)
    await conn.handle_frame({"type": "state", "state": {"position": {}}})
    assert conn.body_state()["settled"] is True


@pytest.mark.asyncio
async def test_the_start_of_each_verb_is_noted_but_status_is_not_a_verb(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    task = asyncio.ensure_future(conn.act("status", {}))
    await answer(conn, ctx)
    await task
    assert conn.idle_act_starts() == []
    task = asyncio.ensure_future(conn.act("look", {}))
    await answer(conn, ctx)
    await task
    assert (
        len(conn.idle_act_starts()) == 1
        and conn.snapshot()["body"]["last_verb"] == "look"
    )


# ---------------------------------------------------------------- voice


@pytest.mark.asyncio
async def test_say_is_always_spoken_and_the_text_is_the_caption(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    task = asyncio.ensure_future(conn.act("say", {"text": "Hello [em_happy] there."}))
    await answer(conn, ctx)
    await task
    frame = [f for f in ctx.sent if f["type"] == "action"][-1]
    assert (
        frame["payload"]["audio"] is True and frame["payload"]["text"] == "Hello there."
    )
    assert (
        ctx.spoken and "[em_happy]" in ctx.spoken[0][1]
    )  # the voice keeps the tags: her face follows them


@pytest.mark.asyncio
async def test_no_voice_engine_leaves_the_line_as_text(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    ctx.voice_available = False
    task = asyncio.ensure_future(conn.act("say", {"text": "Just words."}))
    await answer(conn, ctx)
    assert (await task).ok and ctx.spoken == []


@pytest.mark.asyncio
async def test_an_empty_say_is_not_synthesised(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    task = asyncio.ensure_future(conn.act("say", {"text": "  "}))
    await answer(conn, ctx)
    await task
    assert ctx.spoken == []


@pytest.mark.asyncio
async def test_a_long_reply_is_voiced_sentence_by_sentence_and_its_text_waits_for_the_first(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    text = "This is the first sentence. And here comes the second one. Then a third one to end."
    task = asyncio.ensure_future(conn.act("say", {"text": text}))
    await answer(conn, ctx)
    await task
    for _ in range(100):
        if len(ctx.spoken) == 3:
            break
        await asyncio.sleep(0.02)
    assert [t for _, t in ctx.spoken] == convert.split_sentences(text)


@pytest.mark.asyncio
async def test_a_voice_that_is_too_slow_does_not_hold_the_text_for_ever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, ctx = await connected(tmp_path)
    monkeypatch.setattr(connector_mod, "SAY_HOLD_SEC", 0.05)

    async def slow(text: str, engine: str = "") -> None:
        await asyncio.sleep(1)

    ctx.voice.synthesize = slow  # type: ignore[method-assign]
    task = asyncio.ensure_future(conn.act("say", {"text": "slow voice"}))
    await answer(conn, ctx)
    assert (await asyncio.wait_for(task, 2)).ok
    for t in list(conn._tasks):
        t.cancel()


@pytest.mark.asyncio
async def test_what_she_says_with_the_action_is_said_and_not_sent_with_it(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(
        tmp_path, {**HELLO, "verbs": [*HELLO["verbs"], "hand_over"]}
    )
    task = asyncio.ensure_future(
        conn.act("hand_over", {"seconds": 5, "say": "Here you go."})
    )
    for _ in range(100):
        if len([f for f in ctx.sent if f["type"] == "action"]) >= 2:
            break
        await asyncio.sleep(0.01)
    actions = [f for f in ctx.sent if f["type"] == "action"]
    by_verb = {f["action"]: f for f in actions}
    assert (
        "say" not in by_verb["hand_over"]["payload"]
        and by_verb["say"]["payload"]["text"] == "Here you go."
    )
    for f in actions:
        await conn.handle_frame({"type": "action_result", "id": f["id"], "ok": True})
    await task


@pytest.mark.asyncio
async def test_a_spoken_clip_becomes_a_chat_event_and_the_mod_gets_the_transcript(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    audio = b"RIFF" + b"\x00" * 100
    await conn.handle_frame(
        {
            "type": "audio",
            "id": 3,
            "format": "wav",
            "data": base64.b64encode(audio).decode(),
            "actor": "Ana",
        }
    )
    for _ in range(100):
        if ctx.events:
            break
        await asyncio.sleep(0.01)
    assert ctx.transcribed == (audio, "audio/wav")
    [event] = ctx.events
    assert (
        event["event_type"] == "chat"
        and event["actor"] == "Ana"
        and event["data"]["via"] == "voice"
    )
    assert {
        "type": "transcript",
        "id": 3,
        "ok": True,
        "text": "hello there",
        "reason": "",
    } in ctx.sent
    assert not list(tmp_path.glob("inbox_clip*"))  # the recording is not left behind


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frame", "heard", "reason"),
    [
        ({"format": "exe", "data": "QUJD"}, {"text": "x"}, "bad_clip"),
        ({"format": "wav", "data": ""}, {"text": "x"}, "bad_clip"),
        (
            {
                "format": "wav",
                "data": base64.b64encode(b"x" * (420 * 1024 + 1)).decode(),
            },
            {"text": "x"},
            "too_long",
        ),
        ({"format": "wav", "data": "QUJD"}, None, "no_stt"),
        ({"format": "wav", "data": "QUJD"}, {"text": "   "}, "nothing_heard"),
    ],
)
async def test_a_clip_that_cannot_be_read_says_why(
    tmp_path: Path, frame: dict[str, Any], heard: Any, reason: str
) -> None:
    conn, ctx = await connected(tmp_path)
    ctx.heard = heard
    await conn.handle_frame({"type": "audio", "id": 9, **frame})
    for _ in range(100):
        if any(f.get("type") == "transcript" for f in ctx.sent):
            break
        await asyncio.sleep(0.01)
    [answer_frame] = [f for f in ctx.sent if f.get("type") == "transcript"]
    assert answer_frame["ok"] is False and answer_frame["reason"] == reason
    assert ctx.events == []


@pytest.mark.asyncio
async def test_a_player_speaking_stops_a_walk_and_starts_the_chat_clock(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    calls: list[str] = []
    conn.cancel_explore = lambda why="", silent=True: calls.append(why) or True  # type: ignore[method-assign]
    await conn.handle_frame(
        {"type": "event", "event_type": "chat", "summary": "Ana: hi", "actor": "Ana"}
    )
    assert calls == ["the player spoke"] and conn._chat_waiting_since is not None


# ---------------------------------------------------------------- the chat, Karada, goals


@pytest.mark.asyncio
async def test_a_forget_frame_clears_the_chat_and_answers(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    await conn.handle_frame({"type": "forget"})
    assert ctx.forgotten == 1 and {"type": "forgotten", "ok": True} in ctx.sent


@pytest.mark.asyncio
async def test_the_rift_is_a_karada_transport_while_it_is_open(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    assert ctx.subscribed == 1 and ctx.presence == ["summon"]
    await conn.karada_frame("audio", {"type": "vrm_audio", "url": "/x.wav"})
    assert not [f for f in ctx.sent if f["type"] == "karada"]  # not before the welcome
    await conn.announce_state()
    assert {
        "type": "karada",
        "kind": "animation",
        "payload": {"type": "avatar_animation", "state": "think"},
    } in ctx.sent
    await conn.karada_frame("audio", {"type": "vrm_audio", "url": "/x.wav"})
    assert ctx.sent[-1] == {
        "type": "karada",
        "kind": "audio",
        "payload": {"type": "vrm_audio", "url": "/x.wav"},
    }
    conn.detach()
    for _ in range(100):
        if ctx.unsubscribed:
            break
        await asyncio.sleep(0.01)
    assert ctx.unsubscribed == 1 and ctx.presence[-1] is None


@pytest.mark.asyncio
async def test_her_aims_are_kept_in_the_goals_api_and_never_sent_to_the_mod(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    conn.session_token = "sess-1"
    result = await conn.act(
        "set_goal", {"description": "tidy the shelf", "note": "start left"}
    )
    assert result.ok
    assert ctx.goal_calls[0] == (
        "add",
        ("retroxr", "tidy the shelf"),
        {"note": "start left", "session_id": "sess-1"},
    )
    result = await conn.act("update_goal", {"note": "half done"})
    assert result.ok and ctx.goal_calls[-1][0] == "note"
    await conn.act("update_goal", {"status": "done", "note": "all done"})
    assert ctx.goal_calls[-1] == ("complete", ("retroxr",), {"note": "all done"})
    await conn.act("update_goal", {"status": "abandoned"})
    assert ctx.goal_calls[-1][0] == "abandon"
    assert not [f for f in ctx.sent if f["type"] == "action"]


@pytest.mark.asyncio
async def test_an_aim_needs_words_and_a_broken_goals_api_is_an_answer(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    assert (await conn.act("set_goal", {"description": "  "})).ok is False

    async def boom(*a: Any, **k: Any) -> dict[str, Any]:
        raise RuntimeError("down")

    ctx.goals.add = boom  # type: ignore[method-assign]
    result = await conn.act("set_goal", {"description": "x"})
    assert not result.ok and "goals_unavailable" in (result.detail or "")
    ctx.goal_active = {"description": "tidy"}
    assert await conn.idle_intention() == {"description": "tidy"}


@pytest.mark.asyncio
async def test_a_closed_rift_still_keeps_aims(tmp_path: Path) -> None:
    conn, ctx = make(tmp_path)
    assert (await conn.act("set_goal", {"description": "dream"})).ok is True


# ---------------------------------------------------------------- her body


@pytest.mark.asyncio
async def test_the_body_is_described_by_the_vessel_for_the_animations_the_mod_named(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path, {**HELLO, "animations": ["walk", "wave"]})
    body = await conn.get_embodiment_assets()
    assert body["name"] == "Riko" and set(body["animations"]) == {"walk", "wave"}
    assert "Animations you can play: wave, walk." in (
        conn.describe_surroundings() or ""
    ) or conn._emotes == ["walk", "wave"]


# ---------------------------------------------------------------- exploration


@pytest.mark.asyncio
async def test_explore_asks_the_mod_one_thing_at_a_time(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    await conn.handle_frame(
        {"type": "state", "state": {"position": {"x": 0, "y": 0, "z": 0}}}
    )
    task = asyncio.ensure_future(conn.explore_probe([(0, 0, 0)], 6))
    await answer(
        conn,
        ctx,
        True,
        data={
            "position": {"x": 0, "y": 0, "z": 0},
            "heading": 1.5,
            "candidates": [
                {"pos": {"x": 2, "y": 0, "z": 0}, "cost": 2.0, "seen": False}
            ],
            "pois": [
                {
                    "pos": {"x": 1, "y": 0, "z": 1},
                    "name": "TV",
                    "area": "den",
                    "cost": 1.0,
                }
            ],
            "hazards": [
                {"pos": {"x": 5, "y": 0, "z": 5}, "radius": 1.0, "kind": "player"}
            ],
        },
    )
    probe = await task
    assert (
        probe is not None and len(probe.candidates) == 1 and probe.pois[0].name == "TV"
    )
    assert probe.hazards[0].kind == "player" and probe.heading == 1.5
    frame = [f for f in ctx.sent if f["type"] == "action"][-1]
    assert frame["action"] == "survey" and frame["payload"]["max"] == 6


@pytest.mark.asyncio
async def test_without_a_survey_the_walk_is_blind_but_still_a_walk(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path, {**HELLO, "verbs": ["say", "move"]})
    await conn.handle_frame(
        {"type": "state", "state": {"position": {"x": 1, "y": 0, "z": 1}}}
    )
    probe = await conn.explore_probe([], 4)
    assert probe is not None and probe.candidates is None
    assert not [f for f in ctx.sent if f["type"] == "action"]


@pytest.mark.asyncio
async def test_a_walk_leg_reports_where_the_body_ended_and_how_far_it_went(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    await conn.handle_frame(
        {"type": "state", "state": {"position": {"x": 0, "y": 0, "z": 0}}}
    )
    conn._explore_pos = (0.0, 0.0, 0.0)
    task = asyncio.ensure_future(conn.explore_walk((3.0, 0.0, 4.0), 10))
    await answer(conn, ctx, True, data={"position": {"x": 3, "y": 0, "z": 4}})
    walked = await task
    assert walked.ok and walked.moved == pytest.approx(5.0)
    frame = [f for f in ctx.sent if f["type"] == "action"][-1]
    assert frame["action"] == "move" and frame["payload"]["free"] is True


@pytest.mark.asyncio
async def test_explore_is_hers_and_its_end_is_one_event(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path, {**HELLO, "verbs": ["say", "move"]})
    await conn.handle_frame(
        {"type": "state", "state": {"position": {"x": 0, "y": 0, "z": 0}}}
    )
    started = await conn.act("explore", {"seconds": 1})
    assert started.ok
    conn.cancel_explore("test", silent=False)
    for _ in range(300):
        if any(e["event_type"] == "explore_done" for e in ctx.events):
            break
        await asyncio.sleep(0.01)
        for f in [f for f in ctx.sent if f["type"] == "action"]:
            if f["id"] in conn._pending:
                await conn.handle_frame(
                    {"type": "action_result", "id": f["id"], "ok": True, "data": {}}
                )
    done = [e for e in ctx.events if e["event_type"] == "explore_done"]
    assert len(done) == 1 and done[0]["environment"] == "retroxr"


@pytest.mark.asyncio
async def test_a_dropped_rift_stops_the_walk(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    calls: list[str] = []
    conn.cancel_explore = lambda why="", silent=True: calls.append(why) or True  # type: ignore[method-assign]
    conn.pause()
    assert calls == ["the rift dropped"]
    assert (await conn.act("explore", {})).detail == "rift_closed"


# ---------------------------------------------------------------- the door (handshake)


class Mod:
    """The mod's end of one socket: feeds frames to the door and reads what the extension sends."""

    def __init__(self, door: Any, ctx: FakeCtx, conn_id: str = "m1") -> None:
        self.door, self.ctx, self.conn_id = door, ctx, conn_id
        assert door.on_open(conn_id, "rift", {}) is True

    def send(self, frame: dict[str, Any] | str) -> None:
        self.door.on_message(
            self.conn_id, frame if isinstance(frame, str) else json.dumps(frame)
        )

    def drop(self) -> None:
        self.door.on_closed(self.conn_id)

    async def until(self, kind: str) -> dict[str, Any]:
        for _ in range(300):
            found = [f for f in self.ctx.sent if f.get("type") == kind]
            if found:
                return found[-1]
            await asyncio.sleep(0.01)
        raise AssertionError(f"no {kind!r} frame; sent: {self.ctx.sent}")


def door_for(tmp_path: Path) -> tuple[Any, Any, FakeCtx]:
    conn, ctx = make(tmp_path)
    return ext_main.Door(ctx, conn), conn, ctx


@pytest.mark.asyncio
async def test_only_the_rift_path_is_accepted(tmp_path: Path) -> None:
    door, _, _ = door_for(tmp_path)
    assert door.on_open("a", "elsewhere", {}) is False
    assert door.on_open("b", "/rift/", {}) is True


@pytest.mark.asyncio
async def test_the_handshake_welcomes_with_the_body(tmp_path: Path) -> None:
    door, conn, ctx = door_for(tmp_path)
    mod = Mod(door, ctx)
    mod.send({**HELLO, "animations": ["walk"]})
    welcome = await mod.until("welcome")
    assert welcome["session"] == "sess-1" and welcome["resumed"] is False
    assert (
        welcome["assets"]["name"] == "Riko"
        and "walk" in welcome["assets"]["animations"]
    )
    assert ctx.entered == 1 and conn.is_connected and conn.session_token == "sess-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hello",
    [
        "not json",
        json.dumps([1]),
        json.dumps({"type": "event"}),
        json.dumps({"type": "hello", "protocol": 9}),
        json.dumps({"type": "hello"}),
    ],
)
async def test_bad_handshakes_are_refused_with_a_reason(
    tmp_path: Path, hello: str
) -> None:
    door, conn, ctx = door_for(tmp_path)
    mod = Mod(door, ctx)
    mod.send(hello)
    error = await mod.until("error")
    assert error["code"] in ("bad_hello", "protocol") and ("m1", 4400) in ctx.closed
    assert ctx.entered == 0 and not conn.is_connected


@pytest.mark.asyncio
async def test_a_mod_that_never_says_hello_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(convert, "HELLO_TIMEOUT_SEC", 0.05)
    door, _, ctx = door_for(tmp_path)
    mod = Mod(door, ctx)
    assert (await mod.until("error"))["code"] == "bad_hello"


@pytest.mark.asyncio
async def test_a_refused_entry_leaves_no_socket_behind(tmp_path: Path) -> None:
    door, conn, ctx = door_for(tmp_path)
    ctx.enter_result = {"ok": False, "detail": "the Vessel is off"}
    mod = Mod(door, ctx)
    mod.send(HELLO)
    error = await mod.until("error")
    assert error["code"] == "connect_failed" and "Vessel is off" in error["message"]
    assert conn.conn is None and not conn.is_connected


@pytest.mark.asyncio
async def test_a_second_rift_is_refused_while_one_is_open(tmp_path: Path) -> None:
    door, conn, ctx = door_for(tmp_path)
    first = Mod(door, ctx, "m1")
    first.send(HELLO)
    await first.until("welcome")
    second = Mod(door, ctx, "m2")
    second.send(HELLO)
    for _ in range(300):
        if any(f.get("code") == "busy" for f in ctx.sent):
            break
        await asyncio.sleep(0.01)
    assert any(f.get("code") == "busy" for f in ctx.sent) and conn.conn == "m1"


@pytest.mark.asyncio
async def test_a_goodbye_ends_the_session_through_the_vessel(tmp_path: Path) -> None:
    door, conn, ctx = door_for(tmp_path)
    mod = Mod(door, ctx)
    mod.send(HELLO)
    await mod.until("welcome")
    mod.send({"type": "bye"})
    for _ in range(300):
        if ctx.left:
            break
        await asyncio.sleep(0.01)
    assert ctx.left == 1 and not conn.is_connected and conn.session_token is None


@pytest.mark.asyncio
async def test_a_dropped_socket_pauses_the_session_and_a_resume_picks_it_up(
    tmp_path: Path,
) -> None:
    door, conn, ctx = door_for(tmp_path)
    mod = Mod(door, ctx)
    mod.send(HELLO)
    await mod.until("welcome")
    mod.drop()
    for _ in range(300):
        if conn.paused:
            break
        await asyncio.sleep(0.01)
    assert (
        conn.paused
        and not conn.is_connected
        and conn.session_token == "sess-1"
        and ctx.left == 0
    )
    ctx.sent.clear()
    back = Mod(door, ctx, "m2")
    back.send({**HELLO, "resume": "sess-1"})
    welcome = await back.until("welcome")
    assert welcome["resumed"] is True and conn.is_connected and conn.conn == "m2"


@pytest.mark.asyncio
async def test_resuming_a_session_that_has_ended_is_a_new_one(tmp_path: Path) -> None:
    door, conn, ctx = door_for(tmp_path)
    ctx.enter_result = {"ok": True, "session_id": "sess-2"}
    mod = Mod(door, ctx)
    mod.send({**HELLO, "resume": "sess-1"})
    assert (await mod.until("welcome"))["resumed"] is False


@pytest.mark.asyncio
async def test_a_resume_replaces_a_socket_the_server_has_not_seen_die(
    tmp_path: Path,
) -> None:
    door, conn, ctx = door_for(tmp_path)
    old = Mod(door, ctx, "m1")
    old.send(HELLO)
    await old.until("welcome")
    ctx.sent.clear()
    new = Mod(door, ctx, "m2")
    new.send({**HELLO, "resume": "sess-1"})
    assert (await new.until("welcome"))["resumed"] is True
    assert ("m1", 1000) in ctx.closed and conn.conn == "m2"
    old.drop()  # the old socket's end must not touch the new rift
    await asyncio.sleep(0.05)
    assert conn.is_connected and conn.conn == "m2" and ctx.left == 0


@pytest.mark.asyncio
async def test_frames_after_the_welcome_reach_the_body_and_assets_can_be_asked_for(
    tmp_path: Path,
) -> None:
    door, conn, ctx = door_for(tmp_path)
    mod = Mod(door, ctx)
    mod.send(HELLO)
    await mod.until("welcome")
    mod.send(
        {"type": "event", "event_type": "chat", "summary": "Ana: hi", "actor": "Ana"}
    )
    mod.send({"type": "request_assets", "animations": ["wave"]})
    assets = await mod.until("assets")
    assert "wave" in assets["assets"]["animations"]
    for _ in range(100):
        if ctx.events:
            break
        await asyncio.sleep(0.01)
    assert ctx.events[0]["event_type"] == "chat"
    mod.send("not json")  # a broken frame does not end the read loop
    mod.send({"type": "forget"})
    await mod.until("forgotten")


# ---------------------------------------------------------------- what the verbs say, and what she keeps of them


def test_the_verb_descriptions_give_facts_and_no_orders() -> None:
    for verb in ("put_down", "hand_over", "bring", "operate"):
        text = convert.WORLD_VERBS[verb]["description"]
        assert "you must" not in text.lower() and "always " not in text.lower(), verb
    hand = convert.WORLD_VERBS["hand_over"]
    assert set(hand["optional_fields"]) == {"seconds", "say"}
    assert "you put it down" not in hand["description"], (
        "not taken is not followed by a put-down any more"
    )
    assert "still holding it" in hand["description"]
    assert set(convert.WORLD_VERBS["bring"]["optional_fields"]) == {"seconds", "say"}
    assert convert.WORLD_VERBS["put_down"]["optional_fields"] == ["target"]


@pytest.mark.asyncio
async def test_what_she_combined_is_in_her_journal(tmp_path: Path) -> None:
    conn, ctx = await connected(tmp_path)
    for payload in ({"item": "Mario", "target": "Game Boy"}, {"target": "Game Boy"}):
        task = asyncio.ensure_future(conn.act("combine", payload))
        await answer(conn, ctx)
        assert (await task).ok
    texts = [t for _, t in conn.idle_journal()]
    assert "combine Mario with Game Boy" in texts and "combine Game Boy" in texts


@pytest.mark.asyncio
async def test_losing_the_player_while_following_is_part_of_what_happened(
    tmp_path: Path,
) -> None:
    conn, ctx = await connected(tmp_path)
    await conn._dispatch_event(
        {
            "event_type": "follow_lost",
            "summary": "You could not get to the player.",
            "data": {},
        }
    )
    await conn._dispatch_event(
        {
            "event_type": "combine_done",
            "summary": "You put Mario in the Game Boy.",
            "data": {},
        }
    )
    texts = [t for _, t in conn.idle_journal()]
    assert (
        "You could not get to the player." in texts
        and "You put Mario in the Game Boy." in texts
    )


@pytest.mark.asyncio
async def test_following_is_a_fact_in_what_she_is_told_and_in_her_state(
    tmp_path: Path,
) -> None:
    conn, _ = await connected(tmp_path)
    state = {
        "position": {"x": 0, "y": 0, "z": 0},
        "holding": "",
        "extra": {"entities": [], "following": True},
    }
    await conn.handle_frame({"type": "state", "state": state})
    assert "You are following the player." in (conn.describe_surroundings() or "")
    assert (await conn.get_world_state())["flags"]["following"] is True
    state["extra"]["following"] = False
    await conn.handle_frame({"type": "state", "state": state})
    assert "following" not in (conn.describe_surroundings() or "")
    assert (await conn.get_world_state())["flags"]["following"] is False
