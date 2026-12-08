"""VRM avatar renderer extension.

The renderer itself is the browser module in ``web/`` (``vrm-viewer.mjs`` and its helpers): the
Core's chat page loads it into the stage slot and it draws the avatar from the Karada frames the
page already receives. This process only has to stay up, because the Core serves an extension's
static files while the extension runs. Talks to the Core only through ``ctx``.
"""

from __future__ import annotations

from synth_sdk.runtime import Context


async def main(ctx: Context) -> None:
    ctx.log.info("VRM renderer ready: the chat page loads web/vrm-viewer.mjs")
    await ctx.stopping.wait()
