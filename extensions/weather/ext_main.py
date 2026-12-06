"""Weather extension: the weather in every prompt and an optional daily report.

The place is the one the synth lives in (``core.info``); the data comes from wttr.in. The
extension keeps the last good reading and pushes it to the prompt when it changes, so a prompt
never waits for the network. The daily report asks the model, in the background, to tell the chat
the operator named in ``WEATHER_DAILY_REPORT_TO``; no other chat can be reached. It never
imports SyntH.
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import weather

from synth_sdk.runtime import Context

#: How often the loop looks at the clock, the settings and the data's age.
TICK_SECONDS = 30.0
#: A report is still sent this long after its time (a restart in the morning loses nothing).
CATCH_UP = timedelta(hours=2)
DESTINATION = "WEATHER_DAILY_REPORT_TO"
BLOCK_NAME = "weather"

SPECS: dict[str, Any] = {
    "trigger_weather_report": {
        "description": (
            "Send the trainer a weather update now, in the chat they chose for the daily "
            "report. Takes nothing: the weather is the place the synth lives in."
        ),
        "fields": {},
        "security_level": "low",
    },
}


def as_bool(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def as_int(value: Any, default: int, *, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


class Weather:
    def __init__(self, ctx: Context, client: httpx.AsyncClient) -> None:
        self.ctx = ctx
        self.client = client
        self.text = ""  # the last good reading
        self.place = ""
        self.fetched_at = 0.0
        self.pushed: dict[str, Any] | None = None
        self.refreshing = asyncio.Lock()
        self.warned_day = ""

    async def refresh(self, place: str) -> None:
        """Fetch the weather of ``place`` and keep it when it is real weather."""
        async with self.refreshing:
            outcome = await weather.fetch(self.client, place)
            self.fetched_at = time.monotonic()
            if outcome.ok:
                self.text, self.place = outcome.text, place
                return
            self.ctx.log.warning(f"weather not updated: {outcome.text}")
            if self.place != place:
                # A reading of another place is worse than none.
                self.text, self.place = "", place

    async def push(self) -> None:
        blocks = {BLOCK_NAME: weather.block(self.text)} if self.text else {}
        if blocks != self.pushed:
            await self.ctx.actions.inject(blocks)
            self.pushed = blocks

    async def current(self) -> tuple[dict[str, Any], str, Any]:
        info = await self.ctx.core.get()
        settings = await self.ctx.config.all()
        zone: Any = None
        try:
            zone = ZoneInfo(str(info.get("time_zone") or ""))
        except Exception:  # noqa: BLE001 - an unknown zone is the machine's clock
            zone = None
        return settings, str(info.get("location") or "").strip(), zone

    async def tick(self) -> None:
        settings, place, zone = await self.current()
        if not place:
            if self.text:
                self.text = ""
            await self.push()
            return
        minutes = as_int(settings.get("WEATHER_FETCH_TIME"), 60, low=1, high=1440)
        stale = time.monotonic() - self.fetched_at > minutes * 60
        if place != self.place or not self.text or stale:
            await self.refresh(place)
        await self.push()
        if as_bool(settings.get("WEATHER_DAILY_REPORT_ENABLED")):
            await self.daily_report(settings, zone)

    async def daily_report(self, settings: dict[str, Any], zone: Any) -> None:
        if not self.text:
            return
        now = weather.local_now(zone)
        sent = str(await self.ctx.storage.get("last_report_date", ""))
        report_time = str(settings.get("WEATHER_DAILY_REPORT_TIME") or "06:00")
        if not weather.report_is_due(now, report_time, sent, catch_up=CATCH_UP):
            return
        prompt = weather.report_prompt(
            report_time,
            str(settings.get("WEATHER_DAILY_REPORT_LANGUAGE") or ""),
            self.text,
        )
        today = now.date().isoformat()
        if await self.ctx.chats.turn(
            DESTINATION, prompt, context={"weather": self.text}
        ):
            await self.ctx.storage.set("last_report_date", today)
            self.ctx.log.info("daily weather report asked of the model")
        elif self.warned_day != today:
            self.warned_day = today
            self.ctx.log.warning(
                "daily weather report not sent: no destination chat is set "
                f"({DESTINATION})"
            )

    async def execute(
        self, name: str, payload: dict[str, Any], turn: dict[str, Any]
    ) -> dict[str, Any]:
        if name != "trigger_weather_report":
            return {"status": "skipped", "message": f"unhandled action {name}"}
        settings, place, _ = await self.current()
        if not place:
            return {"status": "error", "message": "the synth has no place set"}
        if not self.text or place != self.place:
            await self.refresh(place)
            await self.push()
        if not self.text:
            return {"status": "error", "message": weather.UNAVAILABLE}
        prompt = weather.report_prompt(
            "",
            str(settings.get("WEATHER_DAILY_REPORT_LANGUAGE") or ""),
            self.text,
            manual=True,
        )
        if await self.ctx.chats.turn(
            DESTINATION, prompt, context={"weather": self.text}
        ):
            return {"status": "ok", "message": "weather update asked of the model"}
        return {
            "status": "error",
            "message": "no chat is set for the weather report: the operator fills in "
            "its setting",
        }


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(follow_redirects=True)


async def main(ctx: Context) -> None:
    async with new_client() as client:
        service = Weather(ctx, client)
        ctx.actions.on_execute(service.execute)
        await ctx.actions.provide(SPECS, display_name="Weather")
        try:
            while not ctx.stopping.is_set():
                try:
                    await service.tick()
                except Exception as exc:  # noqa: BLE001 - one bad round must not end the loop
                    ctx.log.warning(f"weather round failed: {exc}")
                try:
                    await asyncio.wait_for(ctx.stopping.wait(), timeout=TICK_SECONDS)
                except asyncio.TimeoutError:
                    pass
        finally:
            try:
                await ctx.actions.inject({})
            except Exception:  # noqa: BLE001 - the session may already be gone
                pass
