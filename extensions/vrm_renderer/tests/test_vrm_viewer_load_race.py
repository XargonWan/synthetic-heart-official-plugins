"""Runs the viewer's real loadVRM / loadDefaultAnimations / refreshModels (tests/js/load_race.mjs cuts them out
of vrm-viewer.mjs) against fake loaders and checks that overlapping avatar loads leave the newest model."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
VIEWER = HERE.parent / "web" / "vrm-viewer.mjs"
HARNESS = HERE / "js" / "load_race.mjs"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _run(second_refresh_ms: int) -> dict:
    out = subprocess.run(
        ["node", str(HARNESS), str(VIEWER)],
        env={**os.environ, "SECOND_AT": str(second_refresh_ms)},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    "second_refresh_ms",
    [
        20,  # the newer refresh starts while the old model is still being downloaded
        200,  # ... and while the old model is already loading its animations (the case that slipped through)
    ],
)
def test_the_newest_avatar_load_wins(second_refresh_ms: int) -> None:
    result = _run(second_refresh_ms)
    assert result["shown"] == ["new"], result
    assert result["currentModel"] == "new.vrm", result
