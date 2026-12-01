"""The protocol extensions (whichever the repository holds) and the way the Core lets an extension provide one.

Two layers: every protocol extension's manifest, and the Core side (a protocol appears while its
extension is connected, operations are sent to it, the rest fall back to the base protocol, audio
travels as files). The protocols' own logic is tested in the extensions' own folders.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from core.extensions.api import register_core_api
from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.manifest import (
    Manifest,
    Permissions,
    ProtocolProvision,
    Provides,
    load_manifest,
    parse_manifest_text,
)
from core.extensions.media import MediaBridge
from core.extensions.memory_ports import (
    memory_ports,
)
from core.extensions.protocols import CAP_PROTOCOL, attach_protocols
from tests.test_extensions_gateway import Client, Env
from tests.test_extensions_interface_extras import answering
from ext_tests import ROOT
from ext_tests.support.protocols import FakeHost, endpoint

PROTOCOL_DIRS = sorted(
    p
    for p in (ROOT / "extensions").glob("*/")
    if (p / "synth-extension.toml").is_file()
    and load_manifest(p / "synth-extension.toml").provides.protocols
)


class TestManifests:
    @pytest.mark.parametrize("directory", PROTOCOL_DIRS, ids=lambda d: d.name)
    def test_the_extensions_declare_their_protocol_and_the_key_grant(
        self, directory: Path
    ) -> None:
        manifest = load_manifest(directory / "synth-extension.toml")
        assert manifest.provides.protocols
        assert CAP_PROTOCOL in manifest.permissions.capabilities
        assert (directory / "guide.md").is_file() and (directory / "icon.svg").is_file()
    @pytest.mark.parametrize(
        "body, expect",
        [
            ('name = "Bad"\nops = ["tts"]', "lowercase identifier"),
            ('name = "p"\nops = ["fly"]', "unknown operations"),
            ('name = "p"\nops = []', "at least one operation"),
            ('name = "p"\nbase = "p"\nops = ["tts"]', "own base"),
            ('name = "p"\nops = ["tts"]\nkey = 1', "unknown key"),
        ],
    )
    def test_bad_declarations_are_refused(self, body: str, expect: str) -> None:
        from core.extensions.manifest import ManifestError

        text = (
            'schema = 1\n[extension]\nid = "dev/x"\nname = "x"\nversion = "1.0.0"\n'
            '[compat]\ncore_api = ">=0.1"\n[[provides.protocols]]\n' + body
        )
        with pytest.raises(ManifestError) as info:
            parse_manifest_text(text)
        assert expect in str(info.value)


# ------------------------------------------------------------------------ the Core side


def manifest(
    *protocols: ProtocolProvision, caps: tuple[str, ...] = (CAP_PROTOCOL,)
) -> Manifest:
    return Manifest(
        id="dev/proto",
        name="proto",
        version="1.0.0",
        core_api=">=0.1",
        permissions=Permissions(capabilities=caps),
        provides=Provides(protocols=protocols),
    )


HARMONY = ProtocolProvision("harmony", "openai", ("models", "tts", "stt"))
FISHY = ProtocolProvision(
    "fishy", "", ("models", "tts", "list_speakers", "parse_model_id_from_url")
)


class Rig:
    def __init__(self, env: Env, host: FakeHost, tmp: Path) -> None:
        self.env, self.host, self.tmp = env, host, tmp
        self.warnings: list[str] = []

    async def connect(
        self, m: Manifest, grant: tuple[str, ...] = (CAP_PROTOCOL,)
    ) -> Client:
        return await self.env.connect(m, grant=grant)

    def adapter(self, name: str, **kw: Any) -> Any:
        return self.host.factories[name](endpoint(name, **kw), "SECRET")


@pytest_asyncio.fixture
async def rig(tmp_path: Path) -> AsyncIterator[Rig]:
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_core_api(gateway, ports)
    host = FakeHost()
    media = MediaBridge(
        data_dir=lambda ext: tmp_path / "data" / ext,
        uid=lambda ext: None,
        inbound_root=tmp_path / "media",
        resolve_outbound=lambda raw: (None, "refused"),
    )
    (tmp_path / "data" / "dev/proto" / "inbox").mkdir(parents=True)
    the = Rig(Env(gateway, grants, ports), host, tmp_path)
    attach_protocols(gateway, host, media, warn=the.warnings.append)
    try:
        yield the
    finally:
        await the.env.close()


class TestAttach:
    @pytest.mark.asyncio
    async def test_a_protocol_exists_while_its_extension_is_connected(
        self, rig: Rig
    ) -> None:
        assert "harmony" not in rig.host.factories
        await rig.connect(manifest(HARMONY))
        assert "harmony" in rig.host.factories
        await rig.env.close()
        for _ in range(100):
            if "harmony" not in rig.host.factories:
                break
            await asyncio.sleep(0.02)
        assert "harmony" not in rig.host.factories

    @pytest.mark.asyncio
    async def test_without_the_grant_nothing_is_provided(self, rig: Rig) -> None:
        await rig.connect(manifest(HARMONY), grant=("log",))
        assert "harmony" not in rig.host.factories

    @pytest.mark.asyncio
    async def test_a_builtin_protocol_cannot_be_taken_over(self, rig: Rig) -> None:
        original = rig.host.factories["openai"]
        await rig.connect(manifest(ProtocolProvision("openai", "", ("tts",))))
        assert rig.host.factories["openai"] is original
        assert any("built into the Core" in w for w in rig.warnings)

    @pytest.mark.asyncio
    async def test_a_missing_base_protocol_skips_the_dialect(self, rig: Rig) -> None:
        await rig.connect(manifest(ProtocolProvision("odd", "nothere", ("tts",))))
        assert "odd" not in rig.host.factories
        assert any("needs the 'nothere' protocol" in w for w in rig.warnings)


class TestOperations:
    @pytest.mark.asyncio
    async def test_a_listed_operation_goes_to_the_extension_with_the_key(
        self, rig: Rig
    ) -> None:
        client = await rig.connect(manifest(HARMONY))
        seen = answering(
            client,
            {
                "protocol.request": [
                    {
                        "id": "m1",
                        "name": "Model One",
                        "capabilities": {"vox": 1},
                        "languages": [{"code": "EN", "name": "English"}],
                    },
                    {"name": "no id: dropped"},
                    "junk",
                ]
            },
        )
        models = await rig.adapter("harmony").list_models()
        assert [m.id for m in models] == ["m1"]
        assert models[0].capabilities == {"vox": True}
        assert models[0].languages == [{"code": "EN", "name": "English"}]
        (_, params) = seen[0]
        assert params["protocol"] == "harmony" and params["op"] == "models"
        assert params["api_key"] == "SECRET"
        assert params["endpoint"] == {
            "name": "ep",
            "base_url": "https://api.example.org/v1",
            "default_model": "m1",
            "extra_config": {"timeout": 5},
        }
        assert rig.host.base_calls == []  # the Core's adapter was not asked

    @pytest.mark.asyncio
    async def test_an_unlisted_operation_falls_back_to_the_base_protocol(
        self, rig: Rig
    ) -> None:
        client = await rig.connect(manifest(HARMONY))
        seen = answering(client, {"protocol.request": []})
        adapter = rig.adapter("harmony")
        reply = await adapter.chat_completion(
            [{"role": "user", "content": "hi"}], model="x"
        )
        assert reply.content == "from the core"
        assert await adapter.probe_capabilities([]) == {"cortex": True}
        assert await adapter.ping_test(model="x") == (True, "pong")
        assert await adapter.health_check() is True
        assert seen == []  # nothing went to the extension
        assert [name for name, _ in rig.host.base_calls] == [
            "chat",
            "capabilities",
            "ping",
        ]

    @pytest.mark.asyncio
    async def test_without_a_base_an_unlisted_operation_is_unsupported(
        self, rig: Rig
    ) -> None:
        await rig.connect(manifest(FISHY))
        with pytest.raises(NotImplementedError, match="does not implement"):
            await rig.adapter("fishy").chat_completion([], model=None)

    @pytest.mark.asyncio
    async def test_a_voice_comes_back_as_a_file_the_core_reads_and_deletes(
        self, rig: Rig
    ) -> None:
        client = await rig.connect(manifest(HARMONY))
        clip = rig.tmp / "data" / "dev/proto" / "inbox" / "speech.audio"
        clip.write_bytes(b"RIFFaudio")
        seen = answering(client, {"protocol.request": {"path": str(clip)}})
        audio = await rig.adapter("harmony").generate_tts(
            "hello", "voice1", model="m", format="wav"
        )
        assert audio == b"RIFFaudio" and not clip.exists()
        assert seen[0][1]["args"] == {
            "text": "hello",
            "voice": "voice1",
            "kwargs": {"model": "m", "format": "wav"},
        }

    @pytest.mark.asyncio
    async def test_the_extension_cannot_make_the_core_read_another_file(
        self, rig: Rig
    ) -> None:
        client = await rig.connect(manifest(HARMONY))
        secret = rig.tmp / "secret.env"
        secret.write_text("KEY=1")
        for bad in (str(secret), "/etc/passwd", "../../etc/passwd"):
            answering(client, {"protocol.request": {"path": bad}})
            assert await rig.adapter("harmony").generate_tts("x") is None
        assert secret.exists()

    @pytest.mark.asyncio
    async def test_no_audio_is_none_not_an_error(self, rig: Rig) -> None:
        client = await rig.connect(manifest(HARMONY))
        answering(client, {"protocol.request": {}})
        assert await rig.adapter("harmony").generate_tts("x") is None

    @pytest.mark.asyncio
    async def test_audio_to_transcribe_is_staged_for_the_extension_and_removed(
        self, rig: Rig
    ) -> None:
        client = await rig.connect(manifest(HARMONY))
        staged: list[tuple[str, bytes]] = []
        original = client.peer._handler  # noqa: SLF001

        async def handler(method: str, params: Any, notification: bool) -> Any:
            if method == "protocol.request":
                path = Path(params["args"]["path"])
                staged.append((str(path), path.read_bytes()))
                return {"text": "ciao a tutti"}
            return await original(method, params, notification)

        client.peer._handler = handler  # noqa: SLF001
        text = await rig.adapter("harmony").transcribe_audio(
            b"\x01\x02audio", "audio/wav", model="stt"
        )
        assert text == "ciao a tutti"
        (path, content) = staged[0]
        assert content == b"\x01\x02audio"
        assert rig.tmp / "data" / "dev/proto" / "outbox" in Path(path).parents
        assert not Path(path).exists()  # cleaned up when the call returned

    @pytest.mark.asyncio
    async def test_a_request_too_large_for_a_message_is_refused_before_sending(
        self, rig: Rig
    ) -> None:
        client = await rig.connect(manifest(ProtocolProvision("chatty", "", ("chat",))))
        seen = answering(client, {"protocol.request": {"content": "x"}})
        with pytest.raises(Exception, match="too large"):
            await rig.adapter("chatty").chat_completion(
                [{"role": "user", "content": "y" * 900_000}]
            )
        assert seen == []

    @pytest.mark.asyncio
    async def test_the_voice_picker_extras_exist_only_when_declared(
        self, rig: Rig
    ) -> None:
        client = await rig.connect(manifest(FISHY, HARMONY))
        harmony_adapter, fishy_adapter = rig.adapter("harmony"), rig.adapter("fishy")
        # a picker looks for these by name: Harmony has none, the fishy one has two
        assert getattr(harmony_adapter, "list_speakers", None) is None
        assert getattr(fishy_adapter, "fetch_model_detail", None) is None
        assert callable(fishy_adapter.list_speakers)
        answering(
            client, {"protocol.request": [{"reference_id": "a", "title": "A"}, "x"]}
        )
        assert await fishy_adapter.list_speakers() == [
            {"reference_id": "a", "title": "A"}
        ]
        answering(client, {"protocol.request": "abc123"})
        assert (
            await fishy_adapter.parse_model_id_from_url("https://x/?modelId=abc123")
            == "abc123"
        )

    @pytest.mark.asyncio
    async def test_a_worker_thread_with_its_own_loop_can_use_the_adapter(
        self, rig: Rig
    ) -> None:
        # Vox and Auris run their adapters through asyncio.run() in a worker thread.
        client = await rig.connect(manifest(HARMONY))
        answering(client, {"protocol.request": [{"id": "from-thread", "name": "T"}]})
        adapter = rig.adapter("harmony")

        def in_thread() -> list[str]:
            return [m.id for m in asyncio.run(adapter.list_models())]

        assert await asyncio.to_thread(in_thread) == ["from-thread"]

    @pytest.mark.asyncio
    async def test_an_adapter_of_a_gone_extension_says_so(self, rig: Rig) -> None:
        await rig.connect(manifest(HARMONY))
        factory = rig.host.factories["harmony"]
        await rig.env.close()
        with pytest.raises(ValueError, match="is not running"):
            factory(endpoint("harmony"), "k")
