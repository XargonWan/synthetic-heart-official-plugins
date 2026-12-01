"""The Fish Audio protocol extension: its manifest and its own logic, against a fake HTTP service."""

from __future__ import annotations

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from core.external_endpoints.preset_registry import load_presets
from core.extensions.manifest import (
    load_manifest,
)
from ext_tests.support.protocols import mock_client

SRC = Path(__file__).resolve().parent.parent


def load(directory: Path, names: tuple[str, ...]) -> dict[str, Any]:
    """Import an extension's modules the way its process does, then forget them: names
    like ``harmony`` and ``fish`` are too generic to leave in ``sys.modules``."""
    sys.path.insert(0, str(directory))
    try:
        return {n: importlib.import_module(n) for n in names}
    finally:
        sys.path.remove(str(directory))
        for n in names:
            sys.modules.pop(n, None)


fish = load(SRC, ("fish",))["fish"]


class TestManifest:
    def test_fish_is_a_voice_provider_without_chat_or_base(self) -> None:
        (protocol,) = load_manifest(
            SRC / "synth-extension.toml"
        ).provides.protocols
        assert protocol.base == "" and "chat" not in protocol.ops
        assert {
            "tts",
            "list_speakers",
            "fetch_model_detail",
            "parse_model_id_from_url",
        } <= set(protocol.ops)

    def test_the_preset_still_names_the_protocol(self) -> None:
        presets = {p["provider_id"]: p for p in load_presets()}
        assert presets["fish_audio"]["protocol"] == "fish"
        assert presets["fish_audio"]["category"] == "tts"



class TestFish:
    @pytest.mark.asyncio
    async def test_speech_uses_the_reference_id_schema_and_the_model_header(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = mock_client(
            monkeypatch, fish, lambda r: httpx.Response(200, content=b"fake-audio")
        )
        client = fish.Fish(
            {
                "base_url": "https://api.fish.audio/v1/tts",
                "extra_config": {
                    "tts_model": "s2.1-pro-free",
                    "tts_output_format": "wav",
                    "tts_reference_id": "abc123",
                },
            },
            "fa_test",
        )
        assert await client.tts("Ciao", None, {}) == b"fake-audio"
        assert str(seen[0].url) == "https://api.fish.audio/v1/tts"
        assert json.loads(seen[0].content) == {
            "text": "Ciao",
            "format": "wav",
            "reference_id": "abc123",
        }
        assert seen[0].headers["authorization"] == "Bearer fa_test"
        assert seen[0].headers["model"] == "s2.1-pro-free"

    @pytest.mark.asyncio
    async def test_defaults_an_explicit_voice_and_an_unknown_format(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = mock_client(
            monkeypatch, fish, lambda r: httpx.Response(200, content=b"a")
        )
        await fish.Fish({"base_url": ""}, "k").tts("Hi", "voice-42", {"format": "ogg"})
        body = json.loads(seen[0].content)
        assert body["reference_id"] == "voice-42" and body["format"] == "wav"
        assert seen[0].headers["model"] == fish.DEFAULT_MODEL
        assert str(seen[0].url) == fish.DEFAULT_BASE_URL

    @pytest.mark.asyncio
    async def test_a_failed_request_is_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_client(monkeypatch, fish, lambda r: httpx.Response(402, text="no credit"))
        assert await fish.Fish({"base_url": ""}, "k").tts("Hi", None, {}) is None

    def test_the_catalogue_and_the_url_parser(self) -> None:
        assert "s2.1-pro-free" in [m["id"] for m in fish.models()]
        assert all(m["capabilities"] == {"vox": True} for m in fish.models())
        parse = fish.parse_model_id_from_url
        assert parse("abc123") == "abc123"
        assert parse("https://fish.audio/app/text-to-speech/?modelId=xyz") == "xyz"
        assert parse("https://fish.audio/model/tail") == "tail"
        assert parse("") is None

    @pytest.mark.asyncio
    async def test_voices_are_listed_by_tier_without_duplicates(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.params.get("self") == "true":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {"_id": "mine", "title": "Mine"},
                            {"_id": "dup", "title": "Dup"},
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"_id": "pub", "title": "Public", "languages": ["it"]},
                        {"_id": "dup", "title": "Dup"},
                    ]
                },
            )

        seen = mock_client(monkeypatch, fish, handler)
        voices = await fish.Fish(
            {
                "base_url": "https://api.fish.audio/v1/tts",
                "extra_config": {
                    "manual_voices": [
                        {"reference_id": "dup", "title": "Manual"},
                        "junk",
                    ]
                },
            },
            "k",
        ).list_speakers()
        assert [(v["reference_id"], v["tier"]) for v in voices] == [
            ("dup", 1),
            ("mine", 2),
            ("pub", 3),
        ]
        assert voices[0]["title"] == "Manual" and voices[2]["language"] == "it"
        assert {str(r.url).split("?")[0] for r in seen} == {
            "https://api.fish.audio/model"
        }

    @pytest.mark.asyncio
    async def test_a_voice_is_described_for_adding_by_url(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_client(
            monkeypatch,
            fish,
            lambda r: httpx.Response(
                200, json={"_id": "v9", "title": "Nine", "languages": ["en"]}
            ),
        )
        detail = await fish.Fish({"base_url": ""}, "k").fetch_model_detail("v9")
        assert detail == {"reference_id": "v9", "title": "Nine", "language": "en"}
        mock_client(monkeypatch, fish, lambda r: httpx.Response(404, text="no"))
        assert await fish.Fish({"base_url": ""}, "k").fetch_model_detail("v9") is None

    def test_a_key_is_required_to_synthesise(self) -> None:
        with pytest.raises(fish.FishError):
            fish.Fish({"base_url": ""}, "").need_key()

