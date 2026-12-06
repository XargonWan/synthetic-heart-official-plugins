"""Weather from wttr.in: the fetch, the text the model reads and the daily-report schedule.

Nothing here talks to SyntH; ``ext_main.py`` is the only part that does. The functions are
small and pure so they are tested without a network or a clock.
"""

from __future__ import annotations

import asyncio
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Any

import httpx

BASE_URL = "https://wttr.in"
#: wttr.in resets connections that look like anonymous bot traffic; a named client is not.
USER_AGENT = "SyntheticHeart-Weather/1.0"
TIMEOUT_SECONDS = 15.0
ATTEMPTS = 2
RETRY_PAUSE_SECONDS = 1.0

UNAVAILABLE = "Weather is not available right now, try again in a few minutes."

# wttr.in's own condition codes (World Weather Online), grouped by what they say. These are
# numbers the service defines, not words of any language.
_THUNDER = {200, 386, 389, 392, 395}
_SNOW = {
    179, 182, 227, 230, 317, 320, 323, 326, 329, 332, 335, 338, 350, 362, 365, 368, 371,
    374, 377,
}  # fmt: skip
_RAIN = {
    176, 185, 263, 266, 281, 284, 293, 296, 299, 302, 305, 308, 311, 314, 353, 356, 359,
}  # fmt: skip
_FOG = {143, 248, 260}
_CLOUD = {119, 122}
_SUN = {113, 116}


def emoji(code: Any) -> str:
    try:
        number = int(code)
    except (TypeError, ValueError):
        return "🌡️"
    for group, symbol in (
        (_THUNDER, "⛈️"),
        (_SNOW, "❄️"),
        (_RAIN, "🌧️"),
        (_FOG, "🌫️"),
        (_CLOUD, "☁️"),
        (_SUN, "☀️"),
    ):
        if number in group:
            return symbol
    return "🌡️"


@dataclass(frozen=True)
class Reading:
    """What wttr.in said about now."""

    description: str
    temp_c: str
    feels_c: str
    humidity: str
    wind_kmh: str
    wind_dir: str
    cloud_cover: str
    visibility_km: str
    pressure_hpa: str
    code: str


def _missing(value: Any) -> bool:
    return value in (None, "", "N/A")


def parse_reading(data: Any) -> Reading | None:
    """The current condition of a ``?format=j1`` answer, or ``None`` when it lacks what a
    sentence about the weather needs (a description, the temperature, how it feels)."""
    if not isinstance(data, dict):
        return None
    conditions = data.get("current_condition")
    if not isinstance(conditions, list) or not conditions:
        return None
    current = conditions[0]
    if not isinstance(current, dict):
        return None
    described = current.get("weatherDesc")
    description = (
        described[0].get("value", "")
        if isinstance(described, list) and described and isinstance(described[0], dict)
        else ""
    )
    if _missing(description) or _missing(current.get("temp_C")):
        return None
    if _missing(current.get("FeelsLikeC")):
        return None

    def field(key: str) -> str:
        value = current.get(key)
        return "N/A" if _missing(value) else str(value)

    return Reading(
        description=str(description),
        temp_c=field("temp_C"),
        feels_c=field("FeelsLikeC"),
        humidity=field("humidity"),
        wind_kmh=field("windspeedKmph"),
        wind_dir=field("winddir16Point"),
        cloud_cover=field("cloudcover"),
        visibility_km=field("visibility"),
        pressure_hpa=field("pressure"),
        code=field("weatherCode"),
    )


def describe(place: str, reading: Reading) -> str:
    return (
        f"{place}: {emoji(reading.code)} {reading.description} +{reading.temp_c}°C ("
        f"Feels like {reading.feels_c}°C, Humidity {reading.humidity}%, "
        f"Wind {reading.wind_kmh}km/h {reading.wind_dir}, "
        f"Visibility {reading.visibility_km}km, Pressure {reading.pressure_hpa}hPa, "
        f"Cloud cover {reading.cloud_cover}% )"
    )


@dataclass(frozen=True)
class Outcome:
    """A fetch's result: the sentence for the model and whether it is real weather."""

    text: str
    ok: bool


def trouble(place: str, why: str) -> Outcome:
    return Outcome(f"{place}: ⚠️ {why}", False)


async def fetch(client: httpx.AsyncClient, place: str) -> Outcome:
    """Ask wttr.in about ``place``; one retry for a transient failure."""
    url = f"{BASE_URL}/{urllib.parse.quote(place)}?format=j1"
    why = "Weather service error (please try again later)"
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = await client.get(
                url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_SECONDS
            )
            response.raise_for_status()
            if not response.content:
                why = "Weather service returned an empty response"
            else:
                reading = parse_reading(response.json())
                if reading is not None:
                    return Outcome(describe(place, reading), True)
                why = "Weather service returned incomplete data"
        except httpx.HTTPStatusError as exc:
            why = f"Cannot reach weather service (HTTP {exc.response.status_code})"
        except httpx.TimeoutException:
            why = "Cannot reach weather service (timed out)"
        except httpx.TransportError:
            why = "Cannot reach weather service (connection failed)"
        except ValueError:
            why = "Weather service returned invalid data"
        if attempt < ATTEMPTS:
            await asyncio.sleep(RETRY_PAUSE_SECONDS)
    return trouble(place, why)


# -- the daily report ----------------------------------------------------------------------


def parse_report_time(value: str) -> tuple[int, int]:
    """``HH:MM`` as ``(hour, minute)``; anything unreadable is 06:00."""
    try:
        hour_text, minute_text = value.strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (ValueError, AttributeError):
        return 6, 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return 6, 0
    return hour, minute


def report_is_due(
    now: datetime, report_time: str, last_sent: str, *, catch_up: timedelta
) -> bool:
    """Whether today's report should go out now: the time has come, it has not gone out
    today, and the moment is not so long past (a synth started at night does not announce a
    morning report). ``now`` is local time; ``last_sent`` the date (ISO) of the last report."""
    hour, minute = parse_report_time(report_time)
    due_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return due_at <= now <= due_at + catch_up and last_sent != now.date().isoformat()


def local_now(zone: tzinfo | None, clock: datetime | None = None) -> datetime:
    """The current local time in ``zone`` (the Core's clock when ``clock`` is given)."""
    base = clock or datetime.now().astimezone()
    return base.astimezone(zone) if zone is not None else base


def report_prompt(
    report_time: str, language: str, weather: str, *, manual: bool = False
) -> str:
    hint = f"Write the update in {language}. " if language.strip() else ""
    opening = (
        "Manual weather report request. "
        if manual
        else f"It is {report_time or '06:00'} local time. "
    )
    return (
        f"{opening}{hint}The trainer asks you to send them a weather update as a message "
        "in this chat. Use the weather data below to write a short, friendly update. "
        f"Keep it concise. Weather data: {weather}"
    )


def block(text: str) -> dict[str, Any]:
    """The context block the model sees in every prompt."""
    return {"heading": "Weather", "text": text, "when": "always"}
