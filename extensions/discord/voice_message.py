"""A Discord **voice message**: an Ogg/Opus file sent with the voice flag, its length and a
waveform, which Discord shows as a player instead of an audio attachment.

discord.py has no call for it (``Messageable.send`` cannot set the length or the waveform), so
this builds the upload with the library's own request builder and the extension posts it.
"""

from __future__ import annotations

import base64
from typing import Any

import discord
from discord.http import handle_message_parameters

#: ``MessageFlags.is_voice_message``: the message is a voice message.
VOICE_MESSAGE_FLAG = 1 << 13
#: Discord takes at most this many waveform samples.
MAX_WAVEFORM = 256
#: A flat waveform, for a file whose loudness could not be read.
FLAT = 128


def waveform_bytes(bars: list[Any]) -> str:
    """The waveform field: one byte (0-255) per sample, base64, at most 256 of them. A flat
    line when ``bars`` is empty or unusable."""
    values: list[int] = []
    for bar in bars[:MAX_WAVEFORM]:
        try:
            values.append(max(0, min(255, int(bar))))
        except (TypeError, ValueError):
            values = []
            break
    if not values:
        values = [FLAT] * 64
    return base64.b64encode(bytes(values)).decode("ascii")


class VoiceFile(discord.File):
    """A file whose attachment entry carries ``duration_secs`` and ``waveform``."""

    def __init__(self, path: str, duration: float, bars: list[Any]) -> None:
        super().__init__(path, filename="voice-message.ogg")
        self.duration = max(0.1, float(duration))
        self.waveform = waveform_bytes(bars)

    def to_dict(self, index: int) -> dict[str, Any]:
        entry = super().to_dict(index)
        entry["duration_secs"] = self.duration
        entry["waveform"] = self.waveform
        return entry


def voice_file(path: str, duration: float, bars: list[Any]) -> VoiceFile:
    return VoiceFile(path, duration, bars)


def voice_parameters(file: VoiceFile, reference: dict[str, Any] | None) -> Any:
    """The request for ``file`` as a voice message (a context manager: it closes the files).
    A voice message takes no text, no embeds."""
    return handle_message_parameters(
        files=[file],
        flags=discord.MessageFlags._from_value(VOICE_MESSAGE_FLAG),
        message_reference=reference if reference is not None else discord.utils.MISSING,
    )
