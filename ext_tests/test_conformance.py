"""Rules every extension in this repository must keep (see AGENTS.md).

These are a lint, not the security boundary: the real boundary is the process and the
gateway. They catch the mistakes an agent (or a tired human) makes before they ship.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

import pytest

from core.extensions.manifest import load_manifest

EXTENSIONS = Path(__file__).resolve().parent.parent / "extensions"
FORBIDDEN = {"core", "plugins", "interface", "engines"}
SOURCES = sorted(EXTENSIONS.glob("*/synth-extension.toml"))


def python_files(extension: Path) -> list[Path]:
    return [p for p in extension.rglob("*.py") if "lib" not in p.relative_to(extension).parts]


@pytest.mark.parametrize("manifest", SOURCES, ids=lambda p: p.parent.name)
def test_the_manifest_is_valid(manifest: Path) -> None:
    parsed = load_manifest(manifest)
    assert parsed.entry is not None or parsed.kind == "skins"


@pytest.mark.parametrize("manifest", SOURCES, ids=lambda p: p.parent.name)
def test_nothing_imports_the_core(manifest: Path) -> None:
    for path in python_files(manifest.parent):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] not in FORBIDDEN, (
                    f"{path.name} imports {name}: an extension talks to the Core only through synth_sdk"
                )


@pytest.mark.parametrize("manifest", SOURCES, ids=lambda p: p.parent.name)
def test_the_version_is_not_written_in_the_extension_table(manifest: Path) -> None:
    raw = tomllib.loads(manifest.read_text(encoding="utf-8"))
    assert "version" not in raw["extension"], (
        "the version is the newest [[changelog]] entry, not a key of [extension]"
    )


@pytest.mark.parametrize("manifest", SOURCES, ids=lambda p: p.parent.name)
def test_the_newest_changelog_entry_is_the_version(manifest: Path) -> None:
    parsed = load_manifest(manifest)
    assert parsed.changelog, "the manifest has no [[changelog]]"
    assert parsed.version == parsed.changelog[0].version
    assert all(entry.notes for entry in parsed.changelog)


@pytest.mark.parametrize("manifest", SOURCES, ids=lambda p: p.parent.name)
def test_every_setting_declares_its_safety(manifest: Path) -> None:
    """One day the synth can edit its own settings: each says whether that is safe."""
    parsed = load_manifest(manifest)
    missing = [f.key for f in parsed.config if f.safety not in ("safe", "unsafe")]
    assert not missing, f"settings without safety = 'safe' or 'unsafe': {missing}"
    wrong = [f.key for f in parsed.config if f.sensitive and f.safety != "unsafe"]
    assert not wrong, f"a sensitive setting must be unsafe: {wrong}"
