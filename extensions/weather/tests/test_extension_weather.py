"""The weather extension: its manifest, the wttr.in reading, the daily-report rule and the whole
extension through a fake ``ctx``. Nothing here reaches SyntH or the network (a mock transport
answers for wttr.in)."""

from __future__ import annotations

import asyncio
import importlib
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.extensions.actions import clean_specs
from core.extensions.manifest import load_manifest

SRC = Path(__file__).resolve().parent.parent
MANIFEST = load_manifest(SRC / "synth-extension.toml")
_NAMES = ("weather", "ext_main")


def _load() -> dict[str, Any]:
    sys.path.insert(0, str(SRC))
    try:
        return {name: importlib.import_module(name) for name in _NAMES}
    finally:
        sys.path.remove(str(SRC))
        for name in _NAMES:
            sys.modules.pop(name, None)


_MODS = _load()
weather = _MODS["weather"]
ext = _MODS["ext_main"]


def wttr(
    *,
    desc: str = "Sunny",
    temp: str = "21",
    feels: str = "20",
    code: str = "113",
    **extra: str,
) -> dict[str, Any]:
    current: dict[str, Any] = {
        "weatherDesc": [{"value": desc}],
        "temp_C": temp,
        "FeelsLikeC": feels,
        "humidity": "40",
        "windspeedKmph": "11",
        "winddir16Point": "NW",
        "cloudcover": "5",
        "visibility": "10",
        "pressure": "1015",
        "weatherCode": code,
    }
    current.update(extra)
    return {"current_condition": [current]}


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(weather, "RETRY_PAUSE_SECONDS", 0.0)


def client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# -- manifest ----------------------------------------------------------------------------------


def test_manifest_and_specs_agree() -> None:
    assert MANIFEST.id == "official/weather"
    assert set(ext.SPECS) == set(MANIFEST.provides.actions)
    assert set(clean_specs(ext.SPECS, MANIFEST.provides.actions)) == set(ext.SPECS)
    assert "chats.deliver" in MANIFEST.permissions.capabilities
    chat_fields = [field.key for field in MANIFEST.config if field.chat]
    assert chat_fields == [ext.DESTINATION]
    assert MANIFEST.permissions.network == ("wttr.in:443",)


# -- reading ----------------------------------------------------------------------------------


def test_a_complete_answer_becomes_the_sentence_the_model_reads() -> None:
    reading = weather.parse_reading(wttr())
    assert reading is not None
    assert weather.describe("Rome", reading) == (
        "Rome: ☀️ Sunny +21°C (Feels like 20°C, Humidity 40%, Wind 11km/h NW, "
        "Visibility 10km, Pressure 1015hPa, Cloud cover 5% )"
    )


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {},
        {"current_condition": []},
        {"current_condition": ["x"]},
        wttr(desc="N/A"),
        wttr(desc=""),
        wttr(temp=""),
        wttr(feels="N/A"),
        {"current_condition": [{"temp_C": "1", "FeelsLikeC": "1"}]},
    ],
)
def test_an_answer_without_what_a_sentence_needs_is_refused(data: Any) -> None:
    assert weather.parse_reading(data) is None


def test_a_secondary_field_that_is_missing_is_written_as_unknown() -> None:
    data = wttr()
    del data["current_condition"][0]["pressure"]
    reading = weather.parse_reading(data)
    assert reading is not None and reading.pressure_hpa == "N/A"


@pytest.mark.parametrize(
    "code, symbol",
    [
        ("113", "☀️"),
        ("122", "☁️"),
        ("248", "🌫️"),
        ("302", "🌧️"),
        ("338", "❄️"),
        ("389", "⛈️"),
        ("9999", "🌡️"),
        ("x", "🌡️"),
        (None, "🌡️"),
    ],
)
def test_the_symbol_comes_from_the_service_condition_code(
    code: Any, symbol: str
) -> None:
    assert weather.emoji(code) == symbol


# -- fetch ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_asks_for_the_place_with_a_named_client() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=wttr())

    async with client(handler) as http:
        outcome = await weather.fetch(http, "San José, CR")
    assert outcome.ok and outcome.text.startswith("San José, CR: ")
    assert seen[0].url.raw_path == b"/San%20Jos%C3%A9%2C%20CR?format=j1"
    assert seen[0].url.query == b"format=j1"
    assert seen[0].headers["user-agent"] == weather.USER_AGENT


@pytest.mark.asyncio
async def test_one_transient_failure_is_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=wttr())

    async with client(handler) as http:
        outcome = await weather.fetch(http, "Rome")
    assert outcome.ok and len(calls) == 2


@pytest.mark.parametrize(
    "response, why",
    [
        (httpx.Response(500), "HTTP 500"),
        (httpx.Response(200, content=b""), "empty response"),
        (httpx.Response(200, content=b"<html>"), "invalid data"),
        (httpx.Response(200, json={"current_condition": [{}]}), "incomplete data"),
    ],
)
@pytest.mark.asyncio
async def test_a_service_that_keeps_failing_is_reported_not_raised(
    response: httpx.Response, why: str
) -> None:
    async with client(lambda request: response) as http:
        outcome = await weather.fetch(http, "Rome")
    assert not outcome.ok and why in outcome.text and outcome.text.startswith("Rome: ⚠️")


@pytest.mark.asyncio
async def test_a_timeout_and_a_dropped_connection_are_told_apart() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def dropped(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    async with client(slow) as http:
        assert "timed out" in (await weather.fetch(http, "Rome")).text
    async with client(dropped) as http:
        assert "connection failed" in (await weather.fetch(http, "Rome")).text


# -- the daily report --------------------------------------------------------------------------

DAY = datetime(2026, 12, 6, 6, 50, tzinfo=timezone.utc)
CATCH_UP = timedelta(hours=2)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("06:50", (6, 50)),
        (" 7:05 ", (7, 5)),
        ("25:00", (6, 0)),
        ("x", (6, 0)),
        ("", (6, 0)),
    ],
)
def test_the_report_time_falls_back_to_six(
    value: str, expected: tuple[int, int]
) -> None:
    assert weather.parse_report_time(value) == expected


@pytest.mark.parametrize(
    "now_hm, sent, due",
    [
        ((6, 49), "", False),  # not yet
        ((6, 50), "", True),  # the minute
        ((8, 50), "", True),  # the last moment of the catch-up
        ((8, 51), "", False),  # too late: a morning report is not told at noon
        ((6, 55), "2026-12-06", False),  # already sent today
        ((6, 55), "2026-12-05", True),  # sent yesterday
    ],
)
def test_the_report_goes_out_once_a_day_within_its_window(
    now_hm: tuple[int, int], sent: str, due: bool
) -> None:
    now = DAY.replace(hour=now_hm[0], minute=now_hm[1])
    assert weather.report_is_due(now, "06:50", sent, catch_up=CATCH_UP) is due


def test_the_prompt_names_the_language_and_carries_the_weather() -> None:
    prompt = weather.report_prompt("06:50", "Italian", "Rome: ☀️ Sunny")
    assert "06:50 local time" in prompt and "Write the update in Italian." in prompt
    assert prompt.endswith("Weather data: Rome: ☀️ Sunny")
    plain = weather.report_prompt("", "  ", "x", manual=True)
    assert (
        plain.startswith("Manual weather report request.")
        and "Write the update" not in plain
    )


# -- the extension, through a fake ctx ---------------------------------------------------------


class FakeCtx:
    def __init__(self) -> None:
        self.handler: Any = None
        self.provided: dict[str, Any] = {}
        self.injected: list[dict[str, Any]] = []
        self.turns: list[tuple[str, str, dict[str, Any]]] = []
        self.accept_turns = True
        self.store: dict[str, Any] = {}
        self.warnings: list[str] = []
        self.settings: dict[str, Any] = {
            "WEATHER_FETCH_TIME": 60,
            "WEATHER_DAILY_REPORT_ENABLED": False,
            "WEATHER_DAILY_REPORT_TIME": "06:50",
            "WEATHER_DAILY_REPORT_LANGUAGE": "Italian",
            "WEATHER_DAILY_REPORT_TO": "telegram/31",
        }
        self.info: dict[str, Any] = {"location": "Rome", "time_zone": "UTC"}
        self.stopping = asyncio.Event()
        ctx = self

        class Actions:
            def on_execute(self, handler: Any) -> None:
                ctx.handler = handler

            async def provide(
                self, specs: dict[str, Any], *, display_name: str = ""
            ) -> list[str]:
                ctx.provided = specs
                return sorted(specs)

            async def inject(self, blocks: dict[str, Any]) -> None:
                ctx.injected.append(blocks)

        class Config:
            async def all(self) -> dict[str, Any]:
                return dict(ctx.settings)

        class Core:
            async def get(self) -> dict[str, Any]:
                return dict(ctx.info)

        class Storage:
            async def get(self, key: str, default: Any = None) -> Any:
                return ctx.store.get(key, default)

            async def set(self, key: str, value: Any) -> None:
                ctx.store[key] = value

        class Chats:
            async def turn(
                self, target: str, text: str, *, context: dict[str, Any] | None = None
            ) -> bool:
                ctx.turns.append((target, text, context or {}))
                return ctx.accept_turns

        class Log:
            def info(self, message: str) -> None:
                pass

            def warning(self, message: str) -> None:
                ctx.warnings.append(message)

        self.actions, self.config, self.core = Actions(), Config(), Core()
        self.storage, self.chats, self.log = Storage(), Chats(), Log()


class Wttr:
    """A wttr.in that can be told what to answer, counting its calls."""

    def __init__(self) -> None:
        self.calls = 0
        self.answer: httpx.Response = httpx.Response(200, json=wttr())

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return self.answer


def service(fake: Wttr, ctx: FakeCtx) -> Any:
    return ext.Weather(ctx, client(fake))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_tick_puts_the_weather_in_the_prompt_once() -> None:
    ctx, fake = FakeCtx(), Wttr()
    svc = service(fake, ctx)
    await svc.tick()
    await svc.tick()
    assert fake.calls == 1  # the second tick is inside the fetch interval
    assert len(ctx.injected) == 1  # and nothing changed, so nothing was pushed again
    block = ctx.injected[0]["weather"]
    assert block["heading"] == "Weather" and block["when"] == "always"
    assert block["text"].startswith("Rome: ☀️ Sunny")


@pytest.mark.asyncio
async def test_data_older_than_the_interval_is_fetched_again() -> None:
    ctx, fake = FakeCtx(), Wttr()
    svc = service(fake, ctx)
    await svc.tick()
    svc.fetched_at -= 61 * 60
    fake.answer = httpx.Response(200, json=wttr(temp="30", feels="33"))
    await svc.tick()
    assert fake.calls == 2 and "+30°C" in ctx.injected[-1]["weather"]["text"]


@pytest.mark.asyncio
async def test_when_the_service_fails_the_last_good_reading_stays() -> None:
    ctx, fake = FakeCtx(), Wttr()
    svc = service(fake, ctx)
    await svc.tick()
    svc.fetched_at -= 61 * 60
    fake.answer = httpx.Response(500)
    await svc.tick()
    assert len(ctx.injected) == 1 and ctx.warnings  # told in the log, not to the model


@pytest.mark.asyncio
async def test_another_place_never_shows_the_old_places_weather() -> None:
    ctx, fake = FakeCtx(), Wttr()
    svc = service(fake, ctx)
    await svc.tick()
    ctx.info["location"] = "Tokyo"
    fake.answer = httpx.Response(500)
    await svc.tick()
    assert ctx.injected[-1] == {}


@pytest.mark.asyncio
async def test_with_no_place_there_is_nothing_to_look_up() -> None:
    ctx, fake = FakeCtx(), Wttr()
    svc = service(fake, ctx)
    await svc.tick()
    ctx.info["location"] = ""
    await svc.tick()
    assert fake.calls == 1 and ctx.injected[-1] == {}


def at(monkeypatch: pytest.MonkeyPatch, hour: int, minute: int, day: int = 6) -> None:
    moment = datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)
    monkeypatch.setattr(weather, "local_now", lambda zone, clock=None: moment)


@pytest.mark.asyncio
async def test_the_daily_report_is_asked_once_for_the_chat_the_operator_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, fake = FakeCtx(), Wttr()
    ctx.settings["WEATHER_DAILY_REPORT_ENABLED"] = True
    svc = service(fake, ctx)
    at(monkeypatch, 6, 40)
    await svc.tick()
    assert ctx.turns == []  # not its time
    at(monkeypatch, 6, 51)
    await svc.tick()
    await svc.tick()
    assert len(ctx.turns) == 1
    target, text, context = ctx.turns[0]
    assert (
        target == "WEATHER_DAILY_REPORT_TO"
    )  # the setting's name: the Core knows the chat
    assert "Write the update in Italian." in text and context["weather"] in text
    assert ctx.store["last_report_date"] == "2026-12-06"
    at(monkeypatch, 6, 51, day=7)
    await svc.tick()
    assert len(ctx.turns) == 2  # tomorrow is another report


@pytest.mark.asyncio
async def test_a_report_with_no_chat_is_not_marked_sent_and_is_warned_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, fake = FakeCtx(), Wttr()
    ctx.settings["WEATHER_DAILY_REPORT_ENABLED"] = True
    ctx.accept_turns = False
    svc = service(fake, ctx)
    at(monkeypatch, 6, 51)
    await svc.tick()
    await svc.tick()
    assert "last_report_date" not in ctx.store
    assert len([w for w in ctx.warnings if "no destination" in w]) == 1
    ctx.accept_turns = True  # the operator fills the chat in during the window
    await svc.tick()
    assert ctx.store["last_report_date"] == "2026-12-06"


@pytest.mark.asyncio
async def test_a_switched_off_report_is_never_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, fake = FakeCtx(), Wttr()
    svc = service(fake, ctx)
    at(monkeypatch, 6, 51)
    await svc.tick()
    assert ctx.turns == []


@pytest.mark.asyncio
async def test_the_action_asks_for_a_report_now() -> None:
    ctx, fake = FakeCtx(), Wttr()
    svc = service(fake, ctx)
    done = await svc.execute("trigger_weather_report", {}, {})
    assert done["status"] == "ok" and len(ctx.turns) == 1
    assert "Manual weather report request." in ctx.turns[0][1]
    assert fake.calls == 1 and ctx.injected  # it fetched, and the prompt has it too


@pytest.mark.asyncio
async def test_the_action_says_why_it_cannot() -> None:
    ctx, fake = FakeCtx(), Wttr()
    svc = service(fake, ctx)
    ctx.info["location"] = ""
    assert (
        "no place" in (await svc.execute("trigger_weather_report", {}, {}))["message"]
    )
    ctx.info["location"] = "Rome"
    ctx.accept_turns = False
    assert "no chat" in (await svc.execute("trigger_weather_report", {}, {}))["message"]
    fake.answer = httpx.Response(500)
    fresh = service(fake, ctx)
    assert (await fresh.execute("trigger_weather_report", {}, {}))[
        "message"
    ] == weather.UNAVAILABLE
    assert (await svc.execute("other", {}, {}))["status"] == "skipped"


@pytest.mark.asyncio
async def test_main_provides_the_action_and_clears_its_block_when_it_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ext, "new_client", lambda: client(Wttr()))
    ctx = FakeCtx()
    task = asyncio.create_task(ext.main(ctx))  # type: ignore[arg-type]
    for _ in range(200):
        if ctx.handler is not None and ctx.provided:
            break
        await asyncio.sleep(0.01)
    assert set(ctx.provided) == set(MANIFEST.provides.actions)
    ctx.stopping.set()
    await asyncio.wait_for(task, timeout=5)
    assert ctx.injected[-1] == {}


def test_settings_are_read_defensively() -> None:
    assert (
        ext.as_bool(True)
        and ext.as_bool("Yes")
        and not ext.as_bool("")
        and not ext.as_bool(None)
    )
    assert ext.as_int("5", 60, low=1, high=10) == 5
    assert ext.as_int("x", 60, low=1, high=10) == 60
    assert ext.as_int(0, 60, low=1, high=10) == 1
    assert ext.as_int(99, 60, low=1, high=10) == 10
