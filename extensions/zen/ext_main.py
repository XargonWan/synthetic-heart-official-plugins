"""Zen LLM Engine extension.

Zen is a companion container (``synth-zen-llm-engine``) that exposes an
OpenAI-compatible endpoint. All this extension does is make sure that endpoint is
registered with the Core and carries the settings Zen needs; the Core knows nothing
else about Zen.

Removed with this extension's arrival: the Selenium TTS plugins (``zen_ttsfree``,
``zen_elevenlabs``) and ``cleanup_chrome.sh``, in commit bb8db542 (find them with
``git log --diff-filter=D -- plugins_dev/zen_ttsfree.py``). They drove a browser from inside
SyntH and have no place in the Core; if they come back, they belong to the Zen ecosystem.

* On a fresh install (no endpoint at all) it creates ``zen-llm-engine``. It never adds
  one behind an operator who already configured others, and a Zen the operator deleted
  stays deleted while they have other endpoints.
* An existing endpoint only gets the settings it lacks; what the operator set is kept.
* An endpoint still pointing at the pre-rename container name is corrected: the old
  hostname no longer resolves on the Docker network.
"""

from __future__ import annotations

import convert

from synth_sdk.runtime import Context, PermissionDenied


async def main(ctx: Context) -> None:
    name = convert.ENDPOINT_NAME
    try:
        current = await ctx.endpoints.get(name)
        if not current.get("exists"):
            if await ctx.endpoints.has_cortex():
                ctx.log.info(
                    "other endpoints are configured: not adding Zen behind them"
                )
            else:
                base_url = str(
                    await ctx.config.get("ZEN_BASE_URL") or convert.DEFAULT_BASE_URL
                )
                await ctx.endpoints.add(
                    name,
                    base_url,
                    display_label=convert.LABEL,
                    extra_config=convert.EXTRA_CONFIG,
                    subsystem_map=convert.SUBSYSTEMS,
                )
                ctx.log.info(f"registered the {name} endpoint")
        elif current.get("has_key"):
            # The operator keyed the endpoint themselves: it is theirs now.
            ctx.log.warning(f"leaving the {name} endpoint alone: it holds an API key")
        else:
            await ctx.endpoints.fill(name, convert.EXTRA_CONFIG)
            if convert.is_stale(str(current.get("base_url"))):
                base_url = str(
                    await ctx.config.get("ZEN_BASE_URL") or convert.DEFAULT_BASE_URL
                )
                if await ctx.endpoints.repoint(name, base_url):
                    ctx.log.info(f"corrected a stale base URL for {name}")
    except PermissionDenied as exc:
        ctx.log.warning(f"leaving the endpoint alone: {exc}")
    await ctx.stopping.wait()
