"""The Harmony protocol extension: its manifest and its own logic, against a fake HTTP service, and as one real process."""

from __future__ import annotations

from __future__ import annotations

import base64
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiohttp import web

from core.external_endpoints.preset_registry import load_presets
from core.extensions.api import register_core_api
from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.interfaces import InterfacePorts, register_interface_api
from core.extensions.launcher import Launcher
from core.extensions.manifest import (
    load_manifest,
)
from core.extensions.media import MediaBridge
from core.extensions.memory_ports import (
    MemoryInterfaceHost,
    MemoryMessaging,
    memory_ports,
)
from core.extensions.protocols import attach_protocols
from core.extensions.sandbox import RuntimeLayout, SandboxPolicy
from core.extensions.supervisor import RestartPolicy, Supervisor
from tests.support.waiting import wait_until
from tests.test_extensions_runtime import Harness
from ext_tests.support.protocols import FakeHost, endpoint, mock_client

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


harmony = load(SRC, ("harmony",))["harmony"]


class TestManifest:
    def test_harmony_answers_only_what_is_not_openai_shaped(self) -> None:
        (protocol,) = load_manifest(
            SRC / "synth-extension.toml"
        ).provides.protocols
        assert protocol.base == "openai"
        assert set(protocol.ops) == {"models", "tts", "stt"}

    def test_the_preset_still_names_the_protocol(self) -> None:
        presets = {p["provider_id"]: p for p in load_presets()}
        assert presets["harmonyai"]["protocol"] == "harmony"



HARMONY_MODELS = {
    "data": [
        {
            "model_id": "kitten",
            "display_name": "Kitten TTS",
            "model_type": "tts",
            "input_modalities": ["text"],
            "output_modalities": ["audio"],
            "speech_options": {"languages": [{"code": "EN", "name": "English"}, "IT"]},
        },
        {
            "model_id": "whisper",
            "model_type": "stt",
            "capabilities": {"supportsVision": True},
        },
        {
            "model_id": "chat",
            "input_modalities": ["text", "image"],
            "output_modalities": ["text"],
        },
        {"name": "no id"},
    ]
}


class TestHarmony:
    @pytest.mark.asyncio
    async def test_the_model_listing_maps_rich_descriptors_to_subsystems(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = mock_client(
            monkeypatch, harmony, lambda r: httpx.Response(200, json=HARMONY_MODELS)
        )
        models = await harmony.Harmony(
            {"base_url": "https://h.example/v1"}, "KEY"
        ).models()
        by_id = {m["id"]: m for m in models}
        assert set(by_id) == {"kitten", "whisper", "chat"}
        assert by_id["kitten"]["name"] == "Kitten TTS"
        assert by_id["kitten"]["capabilities"] == {"vox": True}
        assert by_id["kitten"]["languages"] == [
            {"code": "EN", "name": "English"},
            {"code": "IT", "name": "IT"},
        ]
        assert by_id["whisper"]["capabilities"] == {
            "auris": True,
            "supportsvision": True,
            "vision": True,
        }
        assert by_id["chat"]["capabilities"] == {"cortex": True, "vision": True}
        assert str(seen[0].url) == "https://h.example/v1/models"
        assert seen[0].headers["authorization"] == "Bearer KEY"

    @pytest.mark.asyncio
    async def test_paths_follow_the_base_url_shape(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = mock_client(monkeypatch, harmony, lambda r: httpx.Response(404, json={}))
        await harmony.Harmony({"base_url": "https://h.example"}, "K").models()
        assert [str(r.url) for r in seen] == [
            "https://h.example/v1/models",
            "https://h.example/models",
        ]

    @pytest.mark.asyncio
    async def test_an_unreachable_endpoint_invents_nothing_an_empty_one_gets_a_placeholder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        mock_client(monkeypatch, harmony, down)
        assert (
            await harmony.Harmony({"base_url": "https://h.example/v1"}, "K").models()
            == []
        )
        mock_client(
            monkeypatch, harmony, lambda r: httpx.Response(200, json={"data": []})
        )
        placeholder = await harmony.Harmony(
            {"base_url": "https://h.example/v1"}, "K"
        ).models()
        assert [m["id"] for m in placeholder] == ["default"]

    @pytest.mark.asyncio
    async def test_speech_is_json_with_a_mode_and_comes_back_base64(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        audio = b"\xff\xfbmp3-bytes"
        seen = mock_client(
            monkeypatch,
            harmony,
            lambda r: httpx.Response(
                200, json={"data": base64.b64encode(audio).decode()}
            ),
        )
        got = await harmony.Harmony({"base_url": "https://h.example/v1"}, "K").tts(
            "Ciao", "v1", {"model": "kitten", "language": "IT", "sample_rate": 22050}
        )
        assert got == audio
        body = json.loads(seen[0].content)
        assert body == {
            "model": "kitten",
            "input": "Ciao",
            "mode": "single_speaker_tts",
            "output_options": {"format": "mp3", "sample_rate": 22050},
            "language": "IT",
            "voice": "v1",
        }
        assert str(seen[0].url) == "https://h.example/v1/audio/speech"

    @pytest.mark.asyncio
    async def test_an_unsupported_language_is_retried_once_in_a_supported_one(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        audio = b"clip"
        calls: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            calls.append(body)
            if body.get("language") == "XX":
                return httpx.Response(
                    200,
                    json={
                        "object": "error",
                        "message": "The model `m` only supports the following languages: ZH, EN, JA.",
                    },
                )
            return httpx.Response(200, json={"data": base64.b64encode(audio).decode()})

        mock_client(monkeypatch, harmony, handler)
        got = await harmony.Harmony({"base_url": "https://h.example/v1"}, "K").tts(
            "hi", None, {"model": "m", "language": "XX"}
        )
        assert got == audio
        assert [c.get("language") for c in calls] == ["XX", "EN"]

    @pytest.mark.asyncio
    async def test_speech_and_transcription_need_a_model(self) -> None:
        client = harmony.Harmony({"base_url": "https://h.example/v1"}, "K")
        assert await client.tts("x", None, {}) is None
        assert await client.stt(b"a", {}) is None

    @pytest.mark.asyncio
    async def test_transcription_sends_base64_audio_and_reads_the_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = mock_client(
            monkeypatch, harmony, lambda r: httpx.Response(200, json={"text": "ciao"})
        )
        text = await harmony.Harmony({"base_url": "https://h.example/v1"}, "K").stt(
            b"\x00\x01", {"model": "whisper", "get_language": True}
        )
        assert text == "ciao"
        body = json.loads(seen[0].content)
        assert body == {
            "model": "whisper",
            "input_audio": base64.b64encode(b"\x00\x01").decode(),
            "get_language": True,
        }

    def test_a_base_url_is_required(self) -> None:
        with pytest.raises(harmony.HarmonyError):
            harmony.Harmony({"base_url": ""}, "K")

    def test_the_fallback_language_only_comes_from_an_error_that_lists_them(
        self,
    ) -> None:
        pick = harmony.pick_fallback_language
        error = {
            "error": "x",
            "message": "only supports the following languages: ZH, JA.",
        }
        assert pick(error, "XX") == "ZH"
        assert pick(error, "ja") is None  # already supported: something else failed
        assert pick({"data": "ok"}, "XX") is None and pick("junk", "XX") is None

# ------------------------------------------------------------ a real extension process


@pytest.fixture(scope="session")
def harmony_lib(tmp_path_factory: pytest.TempPathFactory) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build the extension's lib/")
    target = tmp_path_factory.mktemp("harmony_lib") / "lib"
    done = subprocess.run(
        [uv, "pip", "install", "--offline", "--target", str(target), "httpx>=0.27"],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        pytest.skip(f"cannot build lib/ offline: {done.stderr.strip()[-200:]}")
    return target


class FakeHarmonyService:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, Any], str]] = []
        self._runner: web.AppRunner | None = None
        self.base = ""

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/v1/models", self._models)
        app.router.add_post("/v1/audio/speech", self._speech)
        app.router.add_post("/v1/audio/transcriptions", self._transcribe)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]  # noqa: SLF001
        self.base = f"http://127.0.0.1:{port}/v1"

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    async def _models(self, request: web.Request) -> web.Response:
        self.requests.append(("models", {}, request.headers.get("Authorization", "")))
        return web.json_response(HARMONY_MODELS)

    async def _speech(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.requests.append(("speech", body, request.headers.get("Authorization", "")))
        return web.json_response({"data": base64.b64encode(b"HARMONY-AUDIO").decode()})

    async def _transcribe(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.requests.append(("stt", body, request.headers.get("Authorization", "")))
        heard = base64.b64decode(body["input_audio"]).decode("utf-8", "replace")
        return web.json_response({"text": f"heard: {heard}"})


@pytest.mark.asyncio
async def test_a_harmony_endpoint_works_end_to_end_through_the_real_extension(
    tmp_path: Path, harmony_lib: Path
) -> None:
    service = FakeHarmonyService()
    await service.start()
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_core_api(gateway, ports)
    layout = RuntimeLayout(tmp_path / "extensions")
    media = MediaBridge(
        data_dir=layout.data_dir,
        uid=lambda ext: None,
        inbound_root=tmp_path / "media",
        resolve_outbound=lambda raw: (None, "refused"),
    )
    register_interface_api(
        gateway, InterfacePorts(MemoryInterfaceHost(), MemoryMessaging(), media)
    )
    host = FakeHost()
    attach_protocols(gateway, host, media)
    launcher = Launcher(gateway, layout, SandboxPolicy(drop_privileges=False))
    supervisor = Supervisor(
        launcher,
        RestartPolicy(
            initial_delay=0.05,
            max_delay=0.1,
            max_failures=3,
            hello_timeout=10.0,
            stop_grace=1.0,
            term_wait=0.5,
        ),
    )
    harness = Harness(layout, gateway, grants, ports, launcher, supervisor)
    try:
        manifest_ = load_manifest(SRC / "synth-extension.toml")
        directory = layout.install_dir(manifest_.id)
        directory.mkdir(parents=True)
        for name in ("ext_main.py", "harmony.py"):
            shutil.copy(SRC / name, directory / name)
        (directory / "lib").symlink_to(harmony_lib)
        grants.grant(manifest_.id, *manifest_.permissions.capabilities)
        supervisor.register(manifest_)
        await supervisor.start(manifest_.id)
        await wait_until(lambda: "harmony" in host.factories, 20)

        adapter = host.factories["harmony"](
            endpoint("harmony", base_url=service.base, extra_config={"timeout": 5}),
            "SECRET-KEY",
        )
        models = await adapter.list_models()
        assert {m.id for m in models} == {"kitten", "whisper", "chat"}
        assert next(m for m in models if m.id == "kitten").capabilities == {"vox": True}

        assert (
            await adapter.generate_tts("Ciao", None, model="kitten") == b"HARMONY-AUDIO"
        )
        assert (
            await adapter.transcribe_audio(b"hello there", "audio/wav", model="whisper")
            == "heard: hello there"
        )

        # the key reached Harmony as a bearer token, and no leftover files remain
        assert {auth for _, _, auth in service.requests} == {"Bearer SECRET-KEY"}
        assert [kind for kind, _, _ in service.requests] == ["models", "speech", "stt"]
        data_dir = layout.data_dir(manifest_.id)
        assert (
            list((data_dir / "inbox").glob("*")) == []
            if (data_dir / "inbox").exists()
            else True
        )
        assert harness.stderr == [] or all(
            "Traceback" not in line for _, line in harness.stderr
        )
    finally:
        await supervisor.stop_all()
        await gateway.close_all()
        await service.stop()
