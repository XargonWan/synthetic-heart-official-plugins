"""Discord bot interface extension.

Talks to Discord with discord.py (bundled in ``lib/``) and to the Core only through
``ctx``. It imports nothing from the Core.

Flow: a Discord message -> :meth:`Bridge.on_message` -> ``ctx.interfaces.inbound``; the
Core calls back into :meth:`Bridge.send` (and the activity, reaction, name and avatar
handlers) to act on Discord. The Core owns history, commands, attention and the queue.

Voice channels are in ``calls.py`` (a call is the bot sitting in a voice channel; the Core
runs the conversation). What this extension does not carry over from the in-tree interface
it replaces is the Gemini Live voice session: it needs a duplex-audio API.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import aiohttp
import calls
import convert
import voice_message
import discord

from synth_sdk.runtime import Context

#: The interface's own actions the model may use (see ``Bridge.on_action``).
ACTIONS: dict[str, dict[str, Any]] = {
    "join_voice_discord": {
        "description": "Join a Discord voice channel and talk there as a call.",
        "fields": {
            "interface_path": {
                "type": "string",
                "description": "Use the exact interface_path of the message you are answering.",
                "example": "discord_bot/1234567890/9876543210",
            },
        },
        "notes": [
            "Do not pass a channel id: the voice channel the sender is in is found by itself."
        ],
    },
    "leave_voice_discord": {
        "description": "Leave the Discord voice channel (and end the call) in a server.",
        "fields": {
            "guild_id": {
                "type": "string",
                "description": "The server's id.",
                "example": "1234567890",
                "optional": True,
            },
            "interface_path": {
                "type": "string",
                "description": "Or the interface_path of a message in that server.",
                "example": "discord_bot/1234567890/9876543210",
                "optional": True,
            },
        },
    },
}


class Bridge:
    """One bot account, one process."""

    def __init__(
        self, ctx: Context, client: discord.Client, content_intent: bool = True
    ) -> None:
        self.ctx = ctx
        self.client = client
        #: False when the bot runs without the privileged Message Content intent: Discord then
        #: sends the text only of direct messages and of messages that mention the bot.
        self.content_intent = content_intent
        self.registered = False
        #: Why the bridge gave up on its own (the Core refused it), for the log.
        self.refusal: str | None = None
        self.voice = calls.VoiceHost(ctx, client)
        #: Per conversation: who spoke last and in which voice channel they were. A
        #: ``join_voice_discord`` action does not say who asked, so this is how the channel
        #: to join is found.
        self.last_speaker: dict[str, tuple[str, str | None]] = {}

    # ------------------------------------------------------------- inbound

    async def on_message(self, message: discord.Message) -> None:
        me = self.client.user
        if me is None or message.author.id == me.id:
            return  # our own message
        if message.author.bot:
            return  # another bot: no loops
        if (
            not self.content_intent
            and message.guild is not None
            and not message.content
        ):
            return  # a server message Discord hid from a bot without the intent
        try:
            await self._deliver_inbound(message, me)
        except Exception as exc:  # noqa: BLE001 - one message must not stop the client
            self.ctx.stats.incr("errors", kind="inbound")
            self.ctx.log.error(f"inbound {message.id}: {type(exc).__name__}: {exc}")

    async def _media_quota(self) -> int:
        """The room the Core keeps for received files, all interfaces together. A Core
        that does not say (older, or the permission not granted yet) gets the old 25 MB."""
        try:
            value = (await self.ctx.core.get()).get("media_quota_bytes")
        except Exception:  # noqa: BLE001 - never stop a message for a missing fact
            value = None
        return value if isinstance(value, int) and value >= 0 else convert.MAX_DOWNLOAD

    async def _deliver_inbound(self, message: discord.Message, me: Any) -> None:
        channel = message.channel
        guild = message.guild
        thread_id = channel.id if isinstance(channel, discord.Thread) else None
        roles = {str(r.id): r.name for r in getattr(message, "role_mentions", [])}
        content, mentioned = convert.spell_mentions(
            (message.content or "").strip(),
            bot_id=me.id,
            bot_name=me.name,
            roles=roles,
        )
        if convert.is_ping(content, me.name):
            await channel.send("pong")
            return
        path = convert.build_path(
            guild.id if guild is not None else None,
            channel.id,
            thread_id,
            message.author.id,
        )
        voice_state = getattr(message.author, "voice", None)
        voice_channel = getattr(voice_state, "channel", None)
        self.last_speaker[path] = (
            str(message.author.id),
            None if voice_channel is None else str(voice_channel.id),
        )
        replied = await self._replied_message(message)
        replied_to_bot = replied is not None and replied.author.id == me.id
        files: list[Path] = []
        attachments: list[dict[str, Any]] = []
        unreceived: list[dict[str, Any]] = []
        voice = False
        try:
            for attachment in message.attachments:
                if attachment.size > await self._media_quota():
                    unreceived.append(
                        {
                            "filename": attachment.filename,
                            "reason": "too_large",
                            "size": attachment.size,
                        }
                    )
                    continue
                target = self.ctx.inbox_path(attachment.filename)
                try:
                    target.write_bytes(await attachment.read())
                except Exception as exc:  # noqa: BLE001 - the text must still get through
                    self.ctx.log.warning(
                        f"cannot download {attachment.filename}: {type(exc).__name__}"
                    )
                    with contextlib.suppress(OSError):
                        target.unlink()
                    unreceived.append(
                        {"filename": attachment.filename, "reason": "download_failed"}
                    )
                    continue
                files.append(target)
                mime = attachment.content_type or "application/octet-stream"
                attachments.append(
                    {
                        "path": str(target),
                        "filename": attachment.filename,
                        "mime_type": mime,
                    }
                )
                voice = voice or convert.audio_kind(mime, attachment.filename)
            quoted: list[dict[str, Any]] = []
            if not attachments and replied is not None:
                # A reply to someone's picture or file: the reply is about that media, so it
                # travels with the quoted message (the Core files what it sees in it under
                # that message, and drops it if the reply was not for the synth).
                for attachment in getattr(replied, "attachments", None) or []:
                    if attachment.size > await self._media_quota():
                        unreceived.append(
                            {
                                "filename": attachment.filename,
                                "reason": "too_large",
                                "size": attachment.size,
                            }
                        )
                        continue
                    target = self.ctx.inbox_path(attachment.filename)
                    target.write_bytes(await attachment.read())
                    files.append(target)
                    quoted.append(
                        {
                            "path": str(target),
                            "filename": attachment.filename,
                            "mime_type": attachment.content_type
                            or "application/octet-stream",
                        }
                    )
            notes: list[str] = []
            for sticker in getattr(message, "stickers", []):
                kind = str(
                    getattr(getattr(sticker, "format", None), "name", "")
                ).lower()
                saved = await self._sticker_file(sticker, kind)
                if saved is None:
                    notes.append(convert.sticker_note(sticker.name, kind))
                    continue
                files.append(saved)
                attachments.append(
                    {
                        "path": str(saved),
                        "filename": convert.sticker_filename(sticker.id, sticker.name),
                        "mime_type": "image/png",
                    }
                )
            if notes:
                content = "\n".join(part for part in (content, *notes) if part)
            if attachments:
                quoted = []  # a sticker sent with the reply is the message's own media
            reply_block = self._reply_block(replied)
            if quoted and reply_block is not None:
                reply_block = {**reply_block, "attachments": quoted}
            author = message.author
            await self.ctx.interfaces.inbound(
                convert.INTERFACE_ID,
                path,
                text=content,
                sender_id=str(author.id),
                sender_name=author.display_name or author.name,
                sender_full_name=author.display_name or author.name,
                sender_username=author.name,
                message_id=str(message.id),
                chat_id=str(channel.id),
                thread_id=None if thread_id is None else str(thread_id),
                chat_type="private" if guild is None else "group",
                chat_title=getattr(channel, "name", None),
                reply_to=reply_block,
                is_explicit_trigger=convert.is_explicit(
                    direct=guild is None,
                    mentioned=mentioned,
                    replied_to_bot=replied_to_bot,
                ),
                is_voice_input=voice,
                skip_mention_check=voice,
                timestamp=message.created_at.isoformat(),
                attachments=attachments or None,
                unreceived=unreceived or None,
            )
            self.ctx.stats.incr("inbound")
        finally:
            for file in files:
                with contextlib.suppress(OSError):
                    file.unlink()

    async def _sticker_file(self, sticker: Any, kind: str) -> Path | None:
        """A still (PNG) sticker as a file, or ``None``: other formats cannot be shown."""
        if kind != "png":
            return None
        try:
            data = await self._download(str(sticker.url))
        except Exception as exc:  # noqa: BLE001 - a sticker is not worth losing the message
            self.ctx.log.warning(f"sticker {sticker.id}: {type(exc).__name__}")
            return None
        if not data or len(data) > convert.MAX_STICKER_BYTES:
            return None
        target = self.ctx.inbox_path(convert.sticker_filename(sticker.id, sticker.name))
        target.write_bytes(data)
        return target

    @staticmethod
    async def _download(url: str) -> bytes:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as response:
                response.raise_for_status()
                return await response.read()

    async def _replied_message(self, message: discord.Message) -> Any:
        ref = message.reference
        if ref is None:
            return None
        resolved = ref.resolved
        if isinstance(resolved, discord.Message):
            return resolved
        if ref.message_id is None:
            return None
        try:
            return await message.channel.fetch_message(ref.message_id)
        except discord.HTTPException:
            return None

    @staticmethod
    def _reply_block(replied: Any) -> dict[str, Any] | None:
        if replied is None:
            return None
        return convert.reply_block(
            message_id=replied.id,
            text=replied.content,
            author_id=replied.author.id,
            author_name=getattr(replied.author, "display_name", None)
            or getattr(replied.author, "name", None),
            attachments=list(getattr(replied, "attachments", None) or []),
            stickers=list(getattr(replied, "stickers", None) or []),
        )

    # ------------------------------------------------------------ outbound

    async def _messageable(self, destination: str) -> Any:
        """The channel (or thread) with this id, else the user to message directly."""
        number = int(destination)
        channel = self.client.get_channel(number)
        if channel is None:
            with contextlib.suppress(discord.HTTPException):
                channel = await self.client.fetch_channel(number)
        if channel is not None:
            return channel if hasattr(channel, "send") else None
        user = self.client.get_user(number)
        if user is None:
            with contextlib.suppress(discord.HTTPException):
                user = await self.client.fetch_user(number)
        return user

    async def send(
        self, interface_id: str, payload: dict[str, Any], origin: dict[str, Any]
    ) -> dict[str, Any]:
        destination = convert.destination_of(
            payload.get("interface_path")
        ) or convert.destination_of(origin.get("interface_path"))
        if destination is None:
            return {"ok": False, "error": "no usable discord_bot interface_path"}
        target = await self._messageable(destination)
        if target is None:
            return {"ok": False, "error": f"no Discord channel or user {destination}"}
        reply = convert.usable_reply_id(payload.get("reply_to"), destination)
        text = str(payload.get("text") or "")
        attachments = list(payload.get("attachments") or [])
        if attachments and reply is None:
            # A file answers the message it came with, like the in-tree interface did.
            if convert.destination_of(origin.get("interface_path")) == destination:
                reply = convert.usable_reply_id(origin.get("message_id"), destination)
        chunks = convert.split_text(text)
        if not chunks and not attachments:
            return {"ok": False, "error": "nothing to send"}
        try:
            if attachments:
                voice = bool(payload.get("send_as_voice"))
                rest = list(chunks)  # the text a file did not take as its caption
                for item in attachments:
                    if voice and await self._post_voice(target, item, reply):
                        reply = None  # a voice message takes no text: it follows alone
                        continue
                    file = discord.File(
                        str(item["path"]), filename=str(item.get("name") or "") or None
                    )
                    caption = rest.pop(0) if rest else None
                    await self._post(target, caption, file, reply)
                    reply = None
            else:
                await self._post(target, chunks[0], None, reply)
                rest = chunks[1:]
            for chunk in rest:
                await self._post(target, chunk, None, None)
        except Exception as exc:  # noqa: BLE001 - the Core sees one failed delivery
            self.ctx.stats.incr("errors", kind="outbound")
            self.ctx.log.error(f"send to {destination}: {type(exc).__name__}: {exc}")
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        self.ctx.stats.incr("outbound")
        return {"ok": True}

    async def _post_voice(
        self, target: Any, item: dict[str, Any], reply: int | None
    ) -> bool:
        """Send ``item`` as a Discord **voice message** (the player with the waveform, not an
        audio file). Returns False when it cannot be one, so the caller sends it as a file:
        no length known, not Ogg, or Discord (or a discord.py that changed) refuses it."""
        if item.get("kind") != "audio" or not item.get("duration"):
            return False
        path = str(item["path"])
        if not path.lower().endswith(".ogg"):
            return False  # Discord plays only Ogg/Opus as a voice message
        try:
            file = voice_message.voice_file(
                path, float(item["duration"]), list(item.get("waveform") or [])
            )
            channel = await target._get_channel()
            reference = None
            if reply is not None:
                reference = discord.MessageReference(
                    message_id=reply, channel_id=channel.id, fail_if_not_exists=False
                ).to_message_reference_dict()
            with voice_message.voice_parameters(file, reference) as params:
                data = await target._state.http.send_message(channel.id, params=params)
            target._state.create_message(channel=channel, data=data)
            return True
        except (discord.HTTPException, AttributeError, TypeError, ValueError) as exc:
            self.ctx.log.warning(
                f"voice message not accepted, sent as a file: {type(exc).__name__}: {exc}"
            )
            return False

    @staticmethod
    async def _post(
        target: Any, content: str | None, file: discord.File | None, reply: int | None
    ) -> None:
        """Send; quote ``reply`` when it can be found, plain otherwise."""
        if reply is not None and hasattr(target, "fetch_message"):
            try:
                quoted = await target.fetch_message(reply)
            except discord.HTTPException:
                quoted = None
            if quoted is not None:
                await quoted.reply(content, file=file)
                return
        await target.send(content, file=file)

    async def activity(self, interface_id: str, path: str, kind: str) -> None:
        """ "typing..." (Discord has no wording for recording or uploading)."""
        destination = convert.destination_of(path)
        if destination is None or self.client.user is None:
            return
        if convert.is_direct(path):
            user = self.client.get_user(
                int(destination)
            ) or await self.client.fetch_user(int(destination))
            channel_id = (user.dm_channel or await user.create_dm()).id
        else:
            channel_id = int(destination)
        await self.client.http.send_typing(channel_id)

    async def react(
        self, interface_id: str, chat_id: str, message_id: str, emoji: str
    ) -> bool:
        try:
            channel = await self._messageable(chat_id)
            if channel is None or not hasattr(channel, "fetch_message"):
                return False
            message = await channel.fetch_message(int(message_id))
            await message.add_reaction(emoji)
        except (discord.HTTPException, ValueError):
            return False
        return True

    async def resolve_names(
        self, interface_id: str, chat_id: str | None, thread_id: str | None
    ) -> dict[str, Any]:
        if not chat_id or not str(chat_id).isdigit():
            return {}
        channel = self.client.get_channel(int(chat_id))
        if channel is None:
            return {"chat_name": str(chat_id)}
        guild = getattr(channel, "guild", None)
        if isinstance(channel, discord.Thread):
            parent = channel.parent
            where = (
                f"{guild.name} · #{parent.name}" if guild and parent else channel.name
            )
            return {"chat_name": where, "message_thread_name": channel.name}
        name = getattr(channel, "name", None)
        if guild is not None and name:
            return {"chat_name": f"{guild.name} · #{name}"}
        recipient = getattr(channel, "recipient", None)
        return {"chat_name": getattr(recipient, "display_name", None) or str(chat_id)}

    async def set_avatar(
        self, interface_id: str, image: bytes | None, version: str | None, force: bool
    ) -> bool:
        if not await self.ctx.config.get("DISCORD_BOT_USE_SYNTH_AVATAR"):
            return False
        user = self.client.user
        if user is None or not self.client.is_ready():
            return False
        try:
            await user.edit(avatar=image)
        except discord.HTTPException as exc:
            self.ctx.log.warning(f"avatar update refused ({exc.status})")
            return False
        return True

    # ------------------------------------------------------------- voice

    async def _trainer_ok(self, sender_id: str | None) -> bool:
        """Joining a voice channel is the trainer's (unless the operator opened it)."""
        if not await self.ctx.config.get("DISCORD_VOICE_TRAINER_ONLY"):
            return True
        trainer = await self.ctx.interfaces.trainer(convert.INTERFACE_ID)
        return trainer is not None and sender_id == trainer

    async def on_action(
        self,
        interface_id: str,
        name: str,
        payload: dict[str, Any],
        context: dict[str, Any],
    ) -> dict[str, str]:
        path = payload.get("interface_path") or context.get("interface_path")
        if name == "join_voice_discord":
            sender, voice_channel = self.last_speaker.get(str(path), (None, None))
            if not await self._trainer_ok(sender):
                return {
                    "status": "failed",
                    "message": "Only the trainer can ask me to join voice",
                }
            channel_id = payload.get("channel_id")
            if (
                channel_id is not None
                and str(channel_id) in (convert.levels_of(path) or [])[:1]
            ):
                channel_id = None  # the model gave the server's id: look the channel up
            if (
                channel_id is None
                or await self.voice._voice_channel(channel_id) is None
            ):  # noqa: SLF001
                channel_id = voice_channel
            if channel_id is None and sender is not None:
                found = self.voice.voice_channel_of(sender)
                channel_id = None if found is None else str(found.id)
            if channel_id is None:
                return {
                    "status": "failed",
                    "message": "The sender is not in a voice channel",
                }
            return await self.voice.start_call(channel_id, sender)
        if name == "leave_voice_discord":
            guild_id = payload.get("guild_id") or (convert.levels_of(path) or [None])[0]
            if guild_id is None:
                return {
                    "status": "failed",
                    "message": "Which server? (guild_id or interface_path)",
                }
            return await self.voice.leave(guild_id)
        return {"status": "failed", "message": f"unknown action {name}"}

    async def _leave_command(self, *args: str, interface_path: str = "") -> str:
        """``/leave [server id or channel name]``: leave a voice channel.

        The Core answers ``/leave`` like any command, for the operator only, and hands over the
        chat it was typed in: from a server channel, that server's voice channel is the one left.
        """
        links = [
            (vc.guild, getattr(vc.channel, "name", None))
            for vc in getattr(self.client, "voice_clients", [])
            if getattr(vc, "guild", None) is not None
        ]
        if args:
            target = args[0]
            match = next(
                (
                    g
                    for g, name in links
                    if str(g.id) == target or (name and name.lower() == target.lower())
                ),
                None,
            )
            if match is None:
                return f"❌ I'm not in a voice channel matching '{target}'."
            done = await self.voice.leave(match.id)
            if done["status"] == "success":
                return f"👋 Left voice channel in {match.name}."
            return f"❌ {done['message']}"
        if not links:
            return "❌ I'm not in any voice channels."
        levels = convert.levels_of(interface_path)
        here = [
            g
            for g, _ in links
            if levels and len(levels) >= 2 and str(g.id) == levels[0]
        ]
        chosen = here[0] if here else (links[0][0] if len(links) == 1 else None)
        if chosen is not None:
            done = await self.voice.leave(chosen.id)
            if done["status"] == "success":
                return "👋 Left voice channel."
            return f"❌ {done['message']}"
        lines = ["I'm connected to several voice channels:"] + [
            f"• {g.name} (id {g.id}) in '{name or 'unknown'}'" for g, name in links
        ]
        lines.append("Use `/leave <server id or channel name>` to leave one of them.")
        return "\n".join(lines)

    async def on_voice_state_update(self, member: Any, before: Any, after: Any) -> None:
        try:
            await self.voice.on_voice_state_update(member, before, after)
        except Exception as exc:  # noqa: BLE001 - never let a voice event end the client
            self.ctx.log.warning(f"voice state update: {type(exc).__name__}: {exc}")

    # ------------------------------------------------------------ lifecycle

    async def on_ready(self) -> None:
        if self.registered:
            return  # a reconnect: already known to the Core
        self.registered = True
        user = self.client.user
        try:
            await self._register(user)
        except Exception as exc:  # noqa: BLE001 - e.g. another component has the id
            self.registered = False
            self.refusal = f"the Core refused the interface: {exc}"
            self.ctx.log.error(f"{self.refusal}; disconnecting from Discord")
            await self.client.close()  # never sit online reading what nobody can answer
            return
        self.ctx.log.info(f"connected to Discord as {user}")

    async def _register(self, user: Any) -> None:
        await self.ctx.interfaces.register(
            convert.INTERFACE_ID,
            display_name="Discord Bot",
            bot_id=None if user is None else str(user.id),
            bot_username=None if user is None else user.name,
            path_hint=(
                "discord_bot/<guild_id>/<channel_id>[/<thread_id>] or "
                "discord_bot/<user_id> (DM)"
            ),
            description=(
                "Discord servers (guilds) with channels and threads, and direct messages. "
                "To reply where a message came from, reuse its interface_path."
            ),
            resolve_names=True,
            capabilities=[
                "send_file",
                "send_audio",
                "send_voice",
                "activity",
                "reaction",
                "avatar",
                "call",
            ],
            actions=ACTIONS,
        )
        # stream=True: a Live engine's voice arrives as chunks to play as they come.
        await self.ctx.calls.provider(convert.INTERFACE_ID, stream=True)
        await self.ctx.commands.register(
            "leave",
            self._leave_command,
            usage="/leave [server id or channel name]",
            description="Discord: leave the voice channel the synth is in",
        )


def build_client(message_content: bool = True) -> discord.Client:
    intents = discord.Intents.default()
    # A privileged intent: the operator enables it in the Developer Portal.
    intents.message_content = message_content
    return discord.Client(intents=intents)


def refusal_reason(problem: BaseException | None) -> str:
    """Why the connection ended, in words for the operator."""
    if isinstance(problem, discord.LoginFailure):
        return "Discord refused the token"
    if isinstance(problem, discord.PrivilegedIntentsRequired):
        return "Discord needs the Message Content intent switched on for this bot"
    return f"could not connect to Discord ({type(problem).__name__})"


async def main(ctx: Context) -> None:
    token = str(await ctx.config.get("DISCORD_BOT_TOKEN") or "").strip()
    if not token:
        # Read once, at start: setting DISCORD_BOT_TOKEN restarts the extension (``restart = true``).
        ctx.log.warning(
            "DISCORD_BOT_TOKEN is not configured: Discord is idle until it is set"
        )
        await ctx.stopping.wait()
        return
    if await serve(ctx, token, content_intent=True):
        # The Message Content intent is off for this bot. Rather than sit offline until it is
        # switched on, come online without it: direct messages and mentions still arrive.
        ctx.log.warning(
            "the Message Content intent is off for this bot: running without it, so only "
            "direct messages and messages that mention it are read. Switch it on in the "
            "Discord Developer Portal (Bot > Privileged Gateway Intents) and restart the "
            "extension to read every message"
        )
        await serve(ctx, token, content_intent=False)


async def serve(ctx: Context, token: str, *, content_intent: bool) -> bool:
    """Connect and stay connected until the extension stops.

    Returns True only when Discord refused the connection because the Message Content intent
    is off and ``content_intent`` asked for it, so the caller can try again without it."""
    client = build_client(content_intent)
    bridge = Bridge(ctx, client, content_intent)
    client.event(bridge.on_message)
    client.event(bridge.on_ready)
    client.event(bridge.on_voice_state_update)
    bridge.voice.start()
    ctx.interfaces.on_action(bridge.on_action)
    ctx.interfaces.on_send_message(bridge.send)
    ctx.interfaces.on_activity(bridge.activity)
    ctx.interfaces.on_reaction(bridge.react)
    ctx.interfaces.on_resolve_names(bridge.resolve_names)
    ctx.interfaces.on_set_avatar(bridge.set_avatar)
    run = asyncio.ensure_future(client.start(token))
    stopping = asyncio.ensure_future(ctx.stopping.wait())
    try:
        done, _ = await asyncio.wait(
            {run, stopping}, return_when=asyncio.FIRST_COMPLETED
        )
        if run in done:
            problem = run.exception()
            if content_intent and isinstance(
                problem, discord.PrivilegedIntentsRequired
            ):
                return True
            reason = bridge.refusal or refusal_reason(problem)
            ctx.log.error(f"{reason}: Discord is idle until it is fixed")
            if bridge.registered:
                await ctx.interfaces.set_state(convert.INTERFACE_ID, False, reason)
            await ctx.stopping.wait()
        return False
    finally:
        stopping.cancel()
        with contextlib.suppress(Exception):
            await bridge.voice.stop()
        with contextlib.suppress(Exception):
            await client.close()
        run.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await run
