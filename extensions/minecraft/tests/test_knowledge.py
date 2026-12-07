"""What Minecraft says about its world for the Vessel's consulting (the mechanism is the Vessel's)."""

from __future__ import annotations

import pytest
from mc_testkit import FakeCtx, MinecraftConnector, connector


def test_minecraft_says_what_its_world_is_and_keeps_only_its_own_naming() -> None:
    card = connector.WORLD_CARD
    assert [s["type"] for s in card["sources"]] == ["mediawiki", "web_search"]
    assert card["sources"][0]["api_url"] == "https://minecraft.wiki/api.php"
    assert card["sources"][0]["page_url"].startswith("https://minecraft.wiki/")
    assert not hasattr(MinecraftConnector, "lookup_knowledge"), (
        "the consulting is the Vessel's"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "terms"),
    [
        ("oak_log", ["Oak Log"]),
        ("minecraft:iron_ore", ["Iron Ore"]),
        ("Furnace", []),
        ("", []),
    ],
)
async def test_minecraft_names_a_game_id_the_way_its_wiki_does(
    name: str, terms: list[str]
) -> None:
    conn = MinecraftConnector(FakeCtx())
    got = await conn.subject_terms({"name": name or "x", "id": name})
    assert got == (terms if name else [])
