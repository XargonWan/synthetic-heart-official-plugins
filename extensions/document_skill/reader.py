"""Reading a document on the avatar, part after part.

The speech and the stage are the Core's; this module only paces them: it asks for the next
clip while the current one plays, waits for the length of the one on stage so they never
overlap, and stops when asked, when no voice could make a clip or when nobody is watching.
It takes the two calls as arguments, so it knows nothing of SyntH.
"""

from __future__ import annotations

import asyncio
import contextlib
import wave
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import Any

#: A clip whose length cannot be read (not a WAV) lasts about this many characters a second.
CHARS_PER_SECOND = 14.0
MIN_CLIP_SECONDS = 1.0
MAX_CLIP_SECONDS = 180.0

Synthesize = Callable[[str, str], Coroutine[Any, Any, Path | None]]
Play = Callable[[Path, str, str], Awaitable[bool]]
Sleep = Callable[[float], Awaitable[None]]


def clip_seconds(path: Path, text: str) -> float:
    """How long the clip plays: from its WAV header, else from the length of its text."""
    seconds = 0.0
    with contextlib.suppress(Exception):
        with wave.open(str(path), "rb") as clip:
            seconds = clip.getnframes() / float(clip.getframerate())
    if seconds <= 0:
        seconds = len(text) / CHARS_PER_SECOND
    return max(MIN_CLIP_SECONDS, min(MAX_CLIP_SECONDS, seconds))


class AvatarReader:
    """One reading at a time: a new one replaces the one that is going on."""

    def __init__(
        self,
        synthesize: Synthesize,
        play: Play,
        log: Any,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._synthesize, self._play, self._log, self._sleep = (
            synthesize,
            play,
            log,
            sleep,
        )
        self._task: asyncio.Task[None] | None = None
        self.played = 0
        self.total = 0

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(
        self, parts: list[tuple[str, str]], engine: str, *, first_wait: float
    ) -> str:
        """Begin reading ``parts`` (``(title, text)``). Returns ``""`` when the first clip is
        on the stage, or why it is not (no voice, nobody watching). The reading goes on after this returns."""
        await self.stop()
        first: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.played = 0
        self.total = len(parts)
        self._task = asyncio.create_task(self._run(parts, engine, first))
        try:
            return await asyncio.wait_for(asyncio.shield(first), timeout=first_wait)
        except asyncio.TimeoutError:
            return ""  # the voice is slow, not absent: the reading goes on

    async def stop(self) -> bool:
        """Stop the reading; whether there was one."""
        task, self._task = self._task, None
        if task is None or task.done():
            return False
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        return True

    async def _run(
        self,
        parts: list[tuple[str, str]],
        engine: str,
        first: asyncio.Future[str],
    ) -> None:
        upcoming: asyncio.Task[Path | None] | None = None
        try:
            upcoming = asyncio.create_task(self._synthesize(parts[0][1], engine))
            for index, (_title, text) in enumerate(parts):
                if upcoming is None:
                    return
                try:
                    clip = await upcoming
                except Exception as exc:  # noqa: BLE001 - the voice's trouble is told, not raised
                    clip = None
                    self._log.warning(f"the voice failed: {exc}")
                upcoming = None
                if clip is None:
                    if not first.done():
                        first.set_result("no voice engine could make the speech")
                    self._log.warning("reading stopped: no voice engine made a clip")
                    return
                if index + 1 < len(parts):
                    upcoming = asyncio.create_task(
                        self._synthesize(parts[index + 1][1], engine)
                    )
                try:
                    delivered = await self._play(clip, text, engine)
                finally:
                    with contextlib.suppress(OSError):
                        clip.unlink()
                if not first.done():
                    first.set_result(
                        ""
                        if delivered
                        else "nobody is watching the avatar: the WebUI is not open"
                    )
                if not delivered:
                    self._log.info("reading stopped: nobody is watching the stage")
                    return
                self.played += 1
                await self._sleep(clip_seconds(clip, text))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._log.warning(f"reading failed: {exc}")
            if not first.done():
                first.set_result(f"reading failed: {exc}")
        finally:
            if upcoming is not None:
                upcoming.cancel()
            if not first.done():
                first.set_result("")
