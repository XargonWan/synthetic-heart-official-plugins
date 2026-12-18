"""The Discord bridge, driven with stand-ins for discord.py's objects.

discord.py itself (the gateway, the HTTP client) is the library's to test; what is the
extension's is what it makes of a message and of the Core's replies. The real process is
checked separately (``test_the_extension_loads_in_its_sandbox``).
"""

from __future__ import annotations

import asyncio
import datetime
import importlib
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

SOURCE = Path(__file__).resolve().parent.parent
import discord  # noqa: E402  (the Core's environment has it; the package bundles its own)


def _load() -> Any:
    """The extension's ``ext_main`` (and its ``convert``) by their plain names, without
    leaving them in sys.modules: every extension has both."""
    sys.path.insert(0, str(SOURCE))
    try:
        return importlib.import_module("ext_main")
    finally:
        sys.path.remove(str(SOURCE))
        for name in ("convert", "ext_main", "calls", "voice", "voice_message"):
            sys.modules.pop(name, None)


ext_main = _load()

BOT = SimpleNamespace(id=42, name="Rei", display_name="Rei", bot=True)
ALICE = SimpleNamespace(id=7, name="alice", display_name="Alice", bot=False)
WHEN = datetime.datetime(2026, 11, 28, 10, 0, tzinfo=datetime.timezone.utc)


class Attachment:
    def __init__(self, filename: str, content_type: str, data: bytes = b"data") -> None:
        self.filename, self.content_type, self.data = filename, content_type, data
        self.size = len(data)

    async def read(self) -> bytes:
        return self.data


class Channel:
    """A text channel, a thread or a DM channel: it records what is sent to it."""

    def __init__(
        self, id: int, name: str | None = "general", guild: Any = None
    ) -> None:
        self.id, self.name, self.guild = id, name, guild
        self.sent: list[tuple[str | None, Any]] = []
        self.messages: dict[int, Any] = {}

    async def send(self, content: str | None = None, file: Any = None) -> None:
        self.sent.append((content, file))

    async def fetch_message(self, message_id: int) -> Any:
        if message_id not in self.messages:
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "missing")
        return self.messages[message_id]


class Message:
    def __init__(
        self,
        id: int,
        author: Any,
        content: str,
        channel: Channel,
        guild: Any = None,
        *,
        reference: Any = None,
        attachments: list[Attachment] | None = None,
        roles: list[Any] | None = None,
    ) -> None:
        self.id, self.author, self.content = id, author, content
        self.channel, self.guild, self.reference = channel, guild, reference
        self.attachments = attachments or []
        self.role_mentions = roles or []
        self.created_at = WHEN
        self.replies: list[tuple[str | None, Any]] = []

    async def reply(self, content: str | None = None, file: Any = None) -> None:
        self.replies.append((content, file))

    async def add_reaction(self, emoji: str) -> None:
        self.reacted = emoji


class Client:
    def __init__(self) -> None:
        self.user = BOT
        self.channels: dict[int, Channel] = {}
        self.users: dict[int, Any] = {}
        self.typing: list[int] = []
        self.closed = False
        self.http = SimpleNamespace(send_typing=self._typing)

    async def _typing(self, channel_id: int) -> None:
        self.typing.append(channel_id)

    def get_channel(self, number: int) -> Channel | None:
        return self.channels.get(number)

    async def fetch_channel(self, number: int) -> Channel:
        raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "missing")

    def get_user(self, number: int) -> Any:
        return self.users.get(number)

    async def fetch_user(self, number: int) -> Any:
        raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "missing")

    def is_ready(self) -> bool:
        return True

    async def close(self) -> None:
        self.closed = True


class Ctx:
    def __init__(self, tmp: Path, **config: Any) -> None:
        self.inbound: list[dict[str, Any]] = []
        self.registered: list[dict[str, Any]] = []
        self.config_values = config
        self._tmp = tmp
        self.stats = SimpleNamespace(incr=lambda *a, **k: None)
        self.log = SimpleNamespace(
            info=lambda m: None, warning=lambda m: None, error=lambda m: None
        )
        self.config = SimpleNamespace(get=self._get)
        self.interfaces = SimpleNamespace(
            inbound=self._inbound, register=self._register
        )
        self.provided: list[str] = []
        self.provider_args: list[dict[str, Any]] = []
        self.calls = SimpleNamespace(provider=self._provider)
        self.commands_registered: list[dict[str, Any]] = []
        self.commands = SimpleNamespace(register=self._register_command)

    async def _register_command(self, name: str, handler: Any, **kw: Any) -> None:
        self.commands_registered.append({"name": name, "handler": handler, **kw})

    async def _get(self, key: str) -> Any:
        return self.config_values.get(key)

    async def _inbound(self, interface_id: str, path: str, **kw: Any) -> dict[str, Any]:
        self.inbound.append({"interface_id": interface_id, "path": path, **kw})
        return {"queued": True}

    async def _provider(self, interface_id: str, **kw: Any) -> None:
        self.provided.append(interface_id)
        self.provider_args.append(kw)

    async def _register(self, interface_id: str, **kw: Any) -> dict[str, Any]:
        self.registered.append({"interface_id": interface_id, **kw})
        return {}

    def inbox_path(self, name: str = "file") -> Path:
        return self._tmp / f"in-{name}"


@pytest.fixture
def rig(tmp_path: Path) -> SimpleNamespace:
    client = Client()
    ctx = Ctx(tmp_path)
    return SimpleNamespace(
        ctx=ctx, client=client, bridge=ext_main.Bridge(ctx, client), tmp=tmp_path
    )


GUILD = SimpleNamespace(id=11, name="Home")


class TestInbound:
    @pytest.mark.asyncio
    async def test_a_mention_in_a_server_channel_is_addressed(
        self, rig: SimpleNamespace
    ) -> None:
        channel = Channel(22, "general", GUILD)
        await rig.bridge.on_message(
            Message(100, ALICE, "<@42> hello there", channel, GUILD)
        )
        [call] = rig.ctx.inbound
        assert call["path"] == "discord_bot/11/22"
        assert call["text"] == "@Rei hello there"
        assert call["is_explicit_trigger"] is True
        assert (call["chat_type"], call["chat_id"], call["thread_id"]) == (
            "group",
            "22",
            None,
        )
        assert call["sender_id"] == "7" and call["sender_name"] == "Alice"
        assert call["message_id"] == "100" and call["timestamp"] == WHEN.isoformat()

    @pytest.mark.asyncio
    async def test_a_plain_message_in_a_server_is_not_addressed(
        self, rig: SimpleNamespace
    ) -> None:
        await rig.bridge.on_message(
            Message(101, ALICE, "just chatting", Channel(22, "general", GUILD), GUILD)
        )
        assert rig.ctx.inbound[0]["is_explicit_trigger"] is False

    @pytest.mark.asyncio
    async def test_a_direct_message_is_private_and_addressed(
        self, rig: SimpleNamespace
    ) -> None:
        await rig.bridge.on_message(Message(102, ALICE, "hi", Channel(900, None), None))
        [call] = rig.ctx.inbound
        assert call["path"] == "discord_bot/7"
        assert call["chat_type"] == "private" and call["is_explicit_trigger"] is True

    @pytest.mark.asyncio
    async def test_a_thread_repeats_its_id_in_the_path(
        self, rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class FakeThread(Channel):
            pass

        monkeypatch.setattr(discord, "Thread", FakeThread)
        await rig.bridge.on_message(
            Message(103, ALICE, "in a thread", FakeThread(33, "idea", GUILD), GUILD)
        )
        [call] = rig.ctx.inbound
        assert call["path"] == "discord_bot/11/33/33"
        assert call["thread_id"] == "33" and call["chat_id"] == "33"

    @pytest.mark.asyncio
    async def test_a_reply_to_the_bot_is_addressed_and_quotes_it(
        self, rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(discord, "Message", Message)
        channel = Channel(22, "general", GUILD)
        mine = Message(50, BOT, "earlier answer", channel, GUILD)
        ref = SimpleNamespace(resolved=mine, message_id=50)
        await rig.bridge.on_message(
            Message(104, ALICE, "and then?", channel, GUILD, reference=ref)
        )
        [call] = rig.ctx.inbound
        assert call["is_explicit_trigger"] is True
        assert call["reply_to"] == {
            "sender_name": "Rei",
            "text": "earlier answer",
            "message_id": "50",
            "sender_id": "42",
        }

    @pytest.mark.asyncio
    async def test_a_reply_to_a_picture_brings_the_picture_with_it(
        self, rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(discord, "Message", Message)
        seen: dict[str, bytes] = {}

        async def inbound(interface_id: str, path: str, **kw: Any) -> dict[str, Any]:
            for item in (kw["reply_to"] or {}).get("attachments", []):
                seen[item["filename"]] = Path(item["path"]).read_bytes()
            rig.ctx.inbound.append(kw)
            return {}

        rig.ctx.interfaces.inbound = inbound
        channel = Channel(22, "general", GUILD)
        bob = SimpleNamespace(id=7, name="bob", display_name="Bob", bot=False)
        photo = Message(
            50,
            bob,
            "",
            channel,
            GUILD,
            attachments=[Attachment("cat.png", "image/png", b"PNG")],
        )
        ref = SimpleNamespace(resolved=photo, message_id=50)
        await rig.bridge.on_message(
            Message(104, ALICE, "what is that?", channel, GUILD, reference=ref)
        )
        [call] = rig.ctx.inbound
        assert seen == {"cat.png": b"PNG"}
        assert call["attachments"] is None
        assert call["reply_to"]["media"] == ["attachments"]
        assert not list(rig.tmp.glob("in-*"))  # nothing left behind

    @pytest.mark.asyncio
    async def test_a_reply_with_its_own_file_or_to_one_over_the_storage_brings_no_quoted_file(
        self, rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(discord, "Message", Message)
        channel = Channel(22, "general", GUILD)
        bob = SimpleNamespace(id=7, name="bob", display_name="Bob", bot=False)
        huge = Attachment("film.mkv", "video/x-matroska", b"x")
        huge.size = 600 * 1024 * 1024
        ref = SimpleNamespace(
            resolved=Message(50, bob, "", channel, GUILD, attachments=[huge]),
            message_id=50,
        )
        await rig.bridge.on_message(
            Message(104, ALICE, "thoughts?", channel, GUILD, reference=ref)
        )
        small = Attachment("cat.png", "image/png", b"PNG")
        ref2 = SimpleNamespace(
            resolved=Message(51, bob, "", channel, GUILD, attachments=[small]),
            message_id=51,
        )
        await rig.bridge.on_message(
            Message(
                105,
                ALICE,
                "and mine",
                channel,
                GUILD,
                reference=ref2,
                attachments=[Attachment("mine.png", "image/png", b"MINE")],
            )
        )
        first, second = rig.ctx.inbound
        assert first["attachments"] is None
        assert "attachments" not in first["reply_to"]
        assert first["unreceived"] == [
            {"filename": "film.mkv", "reason": "too_large", "size": 600 * 1024 * 1024}
        ]
        assert [a["filename"] for a in second["attachments"]] == ["mine.png"]
        assert "attachments" not in second["reply_to"]

    @pytest.mark.asyncio
    async def test_roles_are_spelled_by_name(self, rig: SimpleNamespace) -> None:
        await rig.bridge.on_message(
            Message(
                105,
                ALICE,
                "<@&9> assemble",
                Channel(22, "g", GUILD),
                GUILD,
                roles=[SimpleNamespace(id=9, name="mods")],
            )
        )
        assert rig.ctx.inbound[0]["text"] == "@mods assemble"

    @pytest.mark.asyncio
    async def test_its_own_and_other_bots_messages_are_ignored(
        self, rig: SimpleNamespace
    ) -> None:
        channel = Channel(22, "g", GUILD)
        other_bot = SimpleNamespace(id=8, name="b", display_name="B", bot=True)
        await rig.bridge.on_message(Message(1, BOT, "echo", channel, GUILD))
        await rig.bridge.on_message(Message(2, other_bot, "beep", channel, GUILD))
        assert rig.ctx.inbound == []

    @pytest.mark.asyncio
    async def test_ping_is_answered_here_and_not_sent_to_the_core(
        self, rig: SimpleNamespace
    ) -> None:
        channel = Channel(22, "g", GUILD)
        await rig.bridge.on_message(Message(3, ALICE, "<@42> ping", channel, GUILD))
        assert channel.sent == [("pong", None)] and rig.ctx.inbound == []

    @pytest.mark.asyncio
    async def test_a_voice_message_is_voice_input_and_the_file_is_removed_after(
        self, rig: SimpleNamespace
    ) -> None:
        seen: dict[str, Any] = {}

        async def inbound(interface_id: str, path: str, **kw: Any) -> dict[str, Any]:
            for item in kw["attachments"]:
                seen[item["filename"]] = Path(item["path"]).read_bytes()
            rig.ctx.inbound.append(kw)
            return {}

        rig.ctx.interfaces.inbound = inbound
        await rig.bridge.on_message(
            Message(
                106,
                ALICE,
                "",
                Channel(900, None),
                None,
                attachments=[Attachment("voice-message.ogg", "audio/ogg", b"OGG!")],
            )
        )
        [call] = rig.ctx.inbound
        assert call["is_voice_input"] is True and call["skip_mention_check"] is True
        assert seen == {"voice-message.ogg": b"OGG!"}
        assert not list(rig.tmp.glob("in-*"))  # nothing left behind

    @pytest.mark.asyncio
    async def test_a_still_sticker_is_a_picture_and_the_others_are_a_note(
        self, rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fetch(url: str) -> bytes:
            return b"PNGDATA"

        monkeypatch.setattr(rig.bridge, "_download", fetch)
        seen: dict[str, bytes] = {}

        async def inbound(interface_id: str, path: str, **kw: Any) -> dict[str, Any]:
            for item in kw["attachments"] or []:
                seen[item["filename"]] = Path(item["path"]).read_bytes()
            rig.ctx.inbound.append(kw)
            return {}

        rig.ctx.interfaces.inbound = inbound
        png = SimpleNamespace(
            id=1, name="wave", url="http://x/1.png", format=SimpleNamespace(name="png")
        )
        lottie = SimpleNamespace(
            id=2,
            name="dance",
            url="http://x/2.json",
            format=SimpleNamespace(name="lottie"),
        )
        message = Message(109, ALICE, "look", Channel(900, None), None)
        message.stickers = [png, lottie]
        await rig.bridge.on_message(message)
        [call] = rig.ctx.inbound
        assert seen == {"sticker_1_wave.png": b"PNGDATA"}
        assert call["text"].startswith("look\n[A sticker named 'dance'")
        assert "lottie" in call["text"]
        assert not list(rig.tmp.glob("in-*"))

    @pytest.mark.asyncio
    async def test_a_sticker_that_cannot_be_downloaded_becomes_a_note(
        self, rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def broken(url: str) -> bytes:
            raise OSError("offline")

        monkeypatch.setattr(rig.bridge, "_download", broken)
        png = SimpleNamespace(
            id=3, name="wave", url="http://x/3.png", format=SimpleNamespace(name="png")
        )
        message = Message(110, ALICE, "", Channel(900, None), None)
        message.stickers = [png]
        await rig.bridge.on_message(message)
        assert "could not be downloaded" in rig.ctx.inbound[0]["text"]

    @pytest.mark.asyncio
    async def test_an_oversized_attachment_is_not_downloaded(
        self, rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(ext_main.convert, "MAX_DOWNLOAD", 3)
        await rig.bridge.on_message(
            Message(
                107,
                ALICE,
                "big",
                Channel(900, None),
                None,
                attachments=[Attachment("x.bin", "application/octet-stream", b"12345")],
            )
        )
        assert rig.ctx.inbound[0]["attachments"] is None

    @pytest.mark.asyncio
    async def test_a_failing_core_call_does_not_stop_the_client(
        self, rig: SimpleNamespace
    ) -> None:
        async def boom(*a: Any, **k: Any) -> None:
            raise RuntimeError("core down")

        rig.ctx.interfaces.inbound = boom
        await rig.bridge.on_message(Message(108, ALICE, "hi", Channel(900, None), None))


class TestOutbound:
    def prepare(self, rig: SimpleNamespace) -> Channel:
        channel = Channel(22, "general", GUILD)
        rig.client.channels[22] = channel
        return channel

    @pytest.mark.asyncio
    async def test_text_goes_to_the_channel_of_the_path_in_chunks(
        self, rig: SimpleNamespace
    ) -> None:
        channel = self.prepare(rig)
        text = ("a" * 1500) + "\n\n" + ("b" * 1500)
        result = await rig.bridge.send(
            "discord_bot", {"text": text, "interface_path": "discord_bot/11/22"}, {}
        )
        assert result == {"ok": True}
        assert [c for c, _ in channel.sent] == ["a" * 1500, "b" * 1500]

    @pytest.mark.asyncio
    async def test_it_answers_where_the_message_came_from_when_no_path_is_given(
        self, rig: SimpleNamespace
    ) -> None:
        channel = self.prepare(rig)
        await rig.bridge.send(
            "discord_bot", {"text": "hi"}, {"interface_path": "discord_bot/11/22"}
        )
        assert channel.sent == [("hi", None)]

    @pytest.mark.asyncio
    async def test_a_reply_quotes_the_message_and_a_missing_one_is_sent_plain(
        self, rig: SimpleNamespace
    ) -> None:
        channel = self.prepare(rig)
        quoted = Message(500, ALICE, "q", channel, GUILD)
        channel.messages[500] = quoted
        path = "discord_bot/11/22"
        await rig.bridge.send(
            "discord_bot", {"text": "yes", "interface_path": path, "reply_to": 500}, {}
        )
        assert quoted.replies == [("yes", None)] and channel.sent == []
        await rig.bridge.send(
            "discord_bot", {"text": "no", "interface_path": path, "reply_to": 999}, {}
        )
        assert channel.sent == [("no", None)]

    @pytest.mark.asyncio
    async def test_files_are_sent_with_the_text_as_caption_once(
        self, rig: SimpleNamespace
    ) -> None:
        channel = self.prepare(rig)
        one, two = rig.tmp / "one.png", rig.tmp / "two.png"
        one.write_bytes(b"1")
        two.write_bytes(b"2")
        result = await rig.bridge.send(
            "discord_bot",
            {
                "text": "look",
                "interface_path": "discord_bot/11/22",
                "attachments": [
                    {"path": str(one), "name": "one.png"},
                    {"path": str(two), "name": "two.png"},
                ],
            },
            {},
        )
        assert result == {"ok": True}
        assert [(c, f.filename) for c, f in channel.sent] == [
            ("look", "one.png"),
            (None, "two.png"),
        ]

    # --- voice messages -------------------------------------------------------------------

    def voice_channel(self, rig: SimpleNamespace, fail: bool = False) -> Channel:
        """A channel that also records what goes through the low-level voice-message path."""
        channel = self.prepare(rig)
        posted: list[Any] = []

        async def get_channel() -> Channel:
            return channel

        async def send_message(channel_id: int, *, params: Any) -> dict[str, Any]:
            if fail:
                raise discord.HTTPException(
                    SimpleNamespace(status=400, reason="bad"), "no voice here"
                )
            posted.append((channel_id, params.payload, params.multipart))
            return {"id": "1"}

        channel._get_channel = get_channel
        channel._state = SimpleNamespace(
            http=SimpleNamespace(send_message=send_message),
            create_message=lambda **kw: None,
        )
        channel.posted = posted
        return channel

    @staticmethod
    def spoken(path: Path, **extra: Any) -> dict[str, Any]:
        return {
            "text": "",
            "interface_path": "discord_bot/11/22",
            "send_as_voice": True,
            "attachments": [
                {
                    "path": str(path),
                    "name": path.name,
                    "kind": "audio",
                    "duration": 2.5,
                    "waveform": [0, 128, 255],
                    **extra,
                }
            ],
        }

    @pytest.mark.asyncio
    async def test_a_spoken_reply_is_a_discord_voice_message(
        self, rig: SimpleNamespace
    ) -> None:
        import json

        channel = self.voice_channel(rig)
        clip = rig.tmp / "reply.ogg"
        clip.write_bytes(b"OggS")
        result = await rig.bridge.send("discord_bot", self.spoken(clip), {})
        assert result == {"ok": True}
        assert channel.sent == []  # nothing went out as a plain attachment
        [(channel_id, _, multipart)] = channel.posted
        assert channel_id == 22
        body = json.loads(
            next(p["value"] for p in multipart if p["name"] == "payload_json")
        )
        assert body["flags"] == 8192  # IS_VOICE_MESSAGE
        assert "content" not in body  # a voice message takes no text
        [entry] = body["attachments"]
        assert entry["filename"] == "voice-message.ogg"
        assert entry["duration_secs"] == 2.5
        import base64

        assert list(base64.b64decode(entry["waveform"])) == [0, 128, 255]

    @pytest.mark.asyncio
    async def test_the_text_of_a_voice_message_follows_as_a_message(
        self, rig: SimpleNamespace
    ) -> None:
        channel = self.voice_channel(rig)
        clip = rig.tmp / "reply.ogg"
        clip.write_bytes(b"OggS")
        payload = self.spoken(clip)
        payload["text"] = "what I said"
        await rig.bridge.send("discord_bot", payload, {})
        assert len(channel.posted) == 1
        assert channel.sent == [
            ("what I said", None)
        ]  # not lost: a voice message has none

    @pytest.mark.asyncio
    async def test_a_track_stays_a_file_even_when_it_is_ogg(
        self, rig: SimpleNamespace
    ) -> None:
        channel = self.voice_channel(rig)
        clip = rig.tmp / "song.ogg"
        clip.write_bytes(b"OggS")
        payload = self.spoken(clip)
        del payload["send_as_voice"]  # the synth sent a file, not a spoken message
        await rig.bridge.send("discord_bot", payload, {})
        assert channel.posted == []
        assert [f.filename for _, f in channel.sent] == ["song.ogg"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extra, name",
        [
            ({"duration": None}, "reply.ogg"),  # the Core could not measure it
            ({}, "reply.mp3"),  # Discord plays only Ogg as a voice message
            ({"kind": "document"}, "reply.ogg"),
        ],
    )
    async def test_what_cannot_be_a_voice_message_goes_as_a_file(
        self, rig: SimpleNamespace, extra: dict[str, Any], name: str
    ) -> None:
        channel = self.voice_channel(rig)
        clip = rig.tmp / name
        clip.write_bytes(b"x")
        await rig.bridge.send("discord_bot", self.spoken(clip, **extra), {})
        assert channel.posted == []
        assert [f.filename for _, f in channel.sent] == [name]

    @pytest.mark.asyncio
    async def test_a_refused_voice_message_is_sent_as_a_file_not_lost(
        self, rig: SimpleNamespace
    ) -> None:
        channel = self.voice_channel(rig, fail=True)
        clip = rig.tmp / "reply.ogg"
        clip.write_bytes(b"OggS")
        result = await rig.bridge.send("discord_bot", self.spoken(clip), {})
        assert result == {"ok": True}
        assert [f.filename for _, f in channel.sent] == ["reply.ogg"]

    @pytest.mark.asyncio
    async def test_a_user_id_is_a_direct_message(self, rig: SimpleNamespace) -> None:
        dm = Channel(900, None)
        rig.client.users[7] = dm  # a user: ``send`` is all that is used
        result = await rig.bridge.send(
            "discord_bot", {"text": "psst", "interface_path": "discord_bot/7"}, {}
        )
        assert result == {"ok": True} and dm.sent == [("psst", None)]

    @pytest.mark.parametrize(
        "payload",
        [
            {"text": "x"},  # no path, no origin
            {"text": "x", "interface_path": "discord_bot/11/999"},  # nobody there
            {"text": "", "interface_path": "discord_bot/11/22"},  # nothing to send
        ],
    )
    @pytest.mark.asyncio
    async def test_what_cannot_be_delivered_says_so(
        self, rig: SimpleNamespace, payload: dict[str, Any]
    ) -> None:
        self.prepare(rig)
        result = await rig.bridge.send("discord_bot", payload, {})
        assert result["ok"] is False and result["error"]

    @pytest.mark.asyncio
    async def test_a_discord_error_is_one_failed_delivery_not_a_crash(
        self, rig: SimpleNamespace
    ) -> None:
        channel = self.prepare(rig)

        async def refuse(*a: Any, **k: Any) -> None:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no")

        channel.send = refuse  # type: ignore[method-assign]
        result = await rig.bridge.send(
            "discord_bot", {"text": "hi", "interface_path": "discord_bot/11/22"}, {}
        )
        assert result["ok"] is False and "Forbidden" in result["error"]

    @pytest.mark.asyncio
    async def test_typing_reaction_and_names(self, rig: SimpleNamespace) -> None:
        channel = self.prepare(rig)
        message = Message(600, ALICE, "x", channel, GUILD)
        channel.messages[600] = message
        await rig.bridge.activity("discord_bot", "discord_bot/11/22", "typing")
        assert rig.client.typing == [22]
        assert await rig.bridge.react("discord_bot", "22", "600", "👍") is True
        assert message.reacted == "👍"
        assert await rig.bridge.react("discord_bot", "22", "601", "👍") is False
        assert await rig.bridge.resolve_names("discord_bot", "22", None) == {
            "chat_name": "Home · #general"
        }
        assert await rig.bridge.resolve_names("discord_bot", "999", None) == {
            "chat_name": "999"
        }


class TestLeaveCommand:
    """``/leave`` is a command the Core answers (operator only); the extension does the leaving."""

    def voice(self, rig: SimpleNamespace, *guilds: tuple[int, str, str]) -> list[int]:
        rig.client.voice_clients = [
            SimpleNamespace(
                guild=SimpleNamespace(id=number, name=name),
                channel=SimpleNamespace(name=channel),
            )
            for number, name, channel in guilds
        ]
        left: list[int] = []

        async def leave(guild_id: int | str) -> dict[str, str]:
            left.append(int(guild_id))
            return {"status": "success", "message": "ok"}

        rig.bridge.voice.leave = leave
        return left

    @pytest.mark.asyncio
    async def test_it_is_announced_to_the_core_and_no_longer_read_from_chat(
        self, rig: SimpleNamespace
    ) -> None:
        await rig.bridge.on_ready()
        [command] = rig.ctx.commands_registered
        assert command["name"] == "leave" and command["usage"].startswith("/leave")
        left = self.voice(rig, (11, "Home", "Lounge"))
        # Typed in a channel, "/leave" is an ordinary command for the Core to answer.
        await rig.bridge.on_message(
            Message(300, ALICE, "/leave", Channel(22, "general", GUILD), GUILD)
        )
        assert rig.ctx.inbound[0]["text"] == "/leave" and left == []

    @pytest.mark.asyncio
    async def test_the_only_voice_channel_is_left(self, rig: SimpleNamespace) -> None:
        left = self.voice(rig, (11, "Home", "Lounge"))
        assert await rig.bridge._leave_command() == "👋 Left voice channel."
        assert left == [11]

    @pytest.mark.asyncio
    async def test_from_a_server_chat_that_servers_channel_is_left(
        self, rig: SimpleNamespace
    ) -> None:
        left = self.voice(rig, (11, "Home", "Lounge"), (12, "Work", "Desk"))
        reply = await rig.bridge._leave_command(interface_path="discord_bot/12/99")
        assert reply == "👋 Left voice channel." and left == [12]

    @pytest.mark.asyncio
    async def test_with_several_and_no_hint_it_lists_them(
        self, rig: SimpleNamespace
    ) -> None:
        left = self.voice(rig, (11, "Home", "Lounge"), (12, "Work", "Desk"))
        reply = await rig.bridge._leave_command(interface_path="discord_bot/7")
        assert "several voice channels" in reply and "id 12" in reply and left == []

    @pytest.mark.asyncio
    async def test_a_target_by_id_or_channel_name(self, rig: SimpleNamespace) -> None:
        left = self.voice(rig, (11, "Home", "Lounge"), (12, "Work", "Desk"))
        assert "Left voice channel in Work" in await rig.bridge._leave_command("desk")
        assert "Left voice channel in Home" in await rig.bridge._leave_command("11")
        assert left == [12, 11]
        assert "not in a voice channel matching" in await rig.bridge._leave_command("x")

    @pytest.mark.asyncio
    async def test_when_it_is_in_none(self, rig: SimpleNamespace) -> None:
        self.voice(rig)
        assert "not in any voice" in await rig.bridge._leave_command()


class TestLifecycle:
    @pytest.mark.asyncio
    async def test_it_registers_once_with_its_identity(
        self, rig: SimpleNamespace
    ) -> None:
        await rig.bridge.on_ready()
        await rig.bridge.on_ready()  # a reconnect
        [reg] = rig.ctx.registered
        assert reg["interface_id"] == "discord_bot" and reg["bot_id"] == "42"
        assert {"send_file", "activity", "reaction", "avatar", "call"} <= set(
            reg["capabilities"]
        )
        assert set(reg["actions"]) == {"join_voice_discord", "leave_voice_discord"}
        assert rig.ctx.provided == ["discord_bot"]  # it hosts calls
        # it can play a stream, which is what a Live engine's voice needs
        assert rig.ctx.provider_args[0].get("stream") is True

    @pytest.mark.asyncio
    async def test_when_the_core_refuses_the_interface_it_disconnects(
        self, rig: SimpleNamespace
    ) -> None:
        async def refuse(interface_id: str, **kw: Any) -> None:
            raise RuntimeError("interface id 'discord_bot' is already registered")

        rig.ctx.interfaces.register = refuse
        await rig.bridge.on_ready()
        assert rig.client.closed is True and rig.bridge.registered is False
        assert "already registered" in str(rig.bridge.refusal)

    @pytest.mark.parametrize(
        ("problem", "words"),
        [
            (discord.LoginFailure("bad"), "refused the token"),
            (discord.PrivilegedIntentsRequired(None), "Message Content"),
            (OSError("down"), "could not connect"),
        ],
    )
    def test_a_refusal_is_explained(self, problem: Exception, words: str) -> None:
        assert words in ext_main.refusal_reason(problem)

    @pytest.mark.asyncio
    async def test_without_a_token_it_idles(self, tmp_path: Path) -> None:
        ctx = Ctx(tmp_path, DISCORD_BOT_TOKEN="")
        ctx.stopping = asyncio.Event()  # type: ignore[attr-defined]
        task = asyncio.ensure_future(ext_main.main(ctx))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        assert not task.done()
        ctx.stopping.set()
        await asyncio.wait_for(task, 2)

    @pytest.mark.asyncio
    async def test_the_avatar_follows_its_setting(self, rig: SimpleNamespace) -> None:
        rig.ctx.config_values["DISCORD_BOT_USE_SYNTH_AVATAR"] = False
        assert await rig.bridge.set_avatar("discord_bot", b"png", "v1", False) is False


class TestWithoutTheContentIntent:
    """Message Content is a privileged intent the operator must switch on. Until then the bot
    comes online anyway: Discord sends the text of direct messages and mentions only."""

    @pytest.mark.asyncio
    async def test_a_server_message_hidden_by_discord_is_dropped(
        self, rig: SimpleNamespace
    ) -> None:
        rig.bridge.content_intent = False
        await rig.bridge.on_message(
            Message(200, ALICE, "", Channel(22, "general", GUILD), GUILD)
        )
        assert rig.ctx.inbound == []

    @pytest.mark.asyncio
    async def test_mentions_and_direct_messages_still_arrive(
        self, rig: SimpleNamespace
    ) -> None:
        rig.bridge.content_intent = False
        await rig.bridge.on_message(
            Message(201, ALICE, "<@42> hello", Channel(22, "general", GUILD), GUILD)
        )
        await rig.bridge.on_message(Message(202, ALICE, "hi", Channel(900, None), None))
        assert [c["message_id"] for c in rig.ctx.inbound] == ["201", "202"]

    @pytest.mark.asyncio
    async def test_a_refused_intent_makes_it_connect_again_without_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[bool] = []

        async def fake_serve(ctx: Any, token: str, *, content_intent: bool) -> bool:
            asked.append(content_intent)
            return content_intent  # Discord refuses the first, accepts the second

        monkeypatch.setattr(ext_main, "serve", fake_serve)
        ctx = Ctx(tmp_path, DISCORD_BOT_TOKEN="token")
        await ext_main.main(ctx)  # type: ignore[arg-type]
        assert asked == [True, False]

    @pytest.mark.asyncio
    async def test_a_working_connection_is_not_repeated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[bool] = []

        async def fake_serve(ctx: Any, token: str, *, content_intent: bool) -> bool:
            asked.append(content_intent)
            return False

        monkeypatch.setattr(ext_main, "serve", fake_serve)
        await ext_main.main(Ctx(tmp_path, DISCORD_BOT_TOKEN="token"))  # type: ignore[arg-type]
        assert asked == [True]


def test_the_extension_loads_in_its_sandbox(tmp_path: Path) -> None:
    """``python -S -I`` with the package's own ``lib/``: discord.py imports there."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build the extension's lib/")
    lib = tmp_path / "lib"
    from core.extensions.manifest import load_manifest

    requirements = load_manifest(SOURCE / "synth-extension.toml").python_requirements
    done = subprocess.run(
        [uv, "pip", "install", "--offline", "--target", str(lib), *requirements],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        pytest.skip(f"cannot build lib/ offline: {done.stderr.strip()[-200:]}")
    from ext_tests import CORE

    core = CORE
    code = (
        "import sys; sys.path[:0] = [sys.argv[1], sys.argv[2], sys.argv[3]]; "
        "import convert, voice, calls, ext_main, discord; "
        "print(discord.__version__, voice.HAS_VOICE_RECV, voice.apply_patches())"
    )
    run = subprocess.run(
        [sys.executable, "-S", "-I", "-c", code, str(lib), str(SOURCE), str(core)],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr[-400:]
    version, has_recv, patched = run.stdout.split()
    assert version[0].isdigit() and has_recv == "True" and patched == "True"
