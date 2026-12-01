"""Every extension of this repository names its author: XargonWan. (Scarlet-Raine's are in
her own repository.)"""

from __future__ import annotations

import pytest

from core.extensions.manifest import load_manifest
from ext_tests import ROOT

NAMES = sorted(p.name for p in (ROOT / "extensions").iterdir() if p.is_dir())


@pytest.mark.parametrize("name", NAMES)
def test_the_author_is_named(name: str) -> None:
    manifest = load_manifest(ROOT / "extensions" / name / "synth-extension.toml")
    assert manifest.authors == ("XargonWan",)

