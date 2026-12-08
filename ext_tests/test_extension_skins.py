"""The skin extensions (whichever the repository holds) are files only, ship a complete VRM skin,
and are published without being installed by default."""

from __future__ import annotations

import json

import pytest

from core.extensions.manifest import load_manifest
from ext_tests import ROOT

SKINS = sorted(
    p.name
    for p in (ROOT / "extensions").glob("*/")
    if (p / "synth-extension.toml").is_file()
    and load_manifest(p / "synth-extension.toml").kind == "skins"
)


@pytest.mark.parametrize("ext", SKINS)
def test_a_skin_extension_has_no_process_and_vrm_skins(ext: str) -> None:
    base = ROOT / "extensions" / ext
    manifest = load_manifest(base / "synth-extension.toml")
    assert manifest.entry is None
    assert manifest.permissions.capabilities == ()
    assert manifest.provides.skins
    for provided in manifest.provides.skins:
        assert provided.renderers == ("vrm",)
        folder = base / provided.path
        assert any(folder.glob("*.vrm")), "the skin needs its model"
        assert json.loads((folder / "persona.json").read_text(encoding="utf-8"))["name"]
        assert (folder / "preview.png").is_file()


def test_the_skins_are_not_installed_by_default() -> None:
    defaults_file = ROOT / "defaults.txt"
    defaults = {
        line.split("#")[0].strip()
        for line in (defaults_file.read_text(encoding="utf-8").splitlines() if defaults_file.is_file() else [])
    }
    skins = {load_manifest(ROOT / "extensions" / ext / "synth-extension.toml").id for ext in SKINS}
    assert not skins & defaults
