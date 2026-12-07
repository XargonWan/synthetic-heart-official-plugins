# Minecraft

Lets Synth live in a Minecraft world as a bot. It is a **Rift Vessel** connector: it
speaks plain HTTP to a local Node.js **Mineflayer bridge** that this extension starts when
she enters the world, and maps the Vessel's normalized actions (`say` / `move` / `look` /
`use` / `attack` / `follow` / `unfollow` / `respawn` / `status` / `skin`, and the world's
own: mining, crafting, building a base, exploring) to bridge commands. World events are
polled and handed to the Vessel.

What she wants, her bases and the quests of the Ender Dragon questline are kept by the
Vessel (the Goals component and the Vessel's own stores), not by this extension: they stay
where they were when Minecraft was part of the Core. What Minecraft *is* (items, blocks,
mobs, how to craft) she looks up through the Vessel, in the live minecraft.wiki.

**Installed with the extension, not by you.** Node.js (v22) and the bridge's packages
(Mineflayer and friends, from the lockfile) are fetched by SyntH when the extension is
installed, with progress shown by name ("downloading node 22.x"), and removed when no
other extension uses them. Nothing to download at first use, and nothing to do by hand.

## Enabling

1. Install the extension and switch on the **Rift Vessel** and **Goals** (Plugins tab,
   Core components: the Vessel needs Goals).
2. Set the world: `MINECRAFT_SERVER_HOST` / `MINECRAFT_SERVER_PORT` in the extension's
   settings (the defaults are `127.0.0.1` and `44383`). Synth can also join a different
   server on request: the `vessel_connect` action takes optional `host` / `port`, used for
   that connect only.
3. Ask her to enter the world (`vessel_connect`, game `minecraft`). While she is in,
   the embodiment verbs appear as `vessel_minecraft_<verb>`.

> **World on the same machine as SyntH?** Leave `MINECRAFT_SERVER_HOST` at `127.0.0.1`
> and open the world to LAN. When SyntH runs in Docker a loopback host is **automatically
> remapped** to `host.docker.internal` (the `extra_hosts` entry of `docker-compose.yml`).
> A real LAN / remote / VPN address is never remapped; no software can reach an
> unroutable host.

## Server prerequisites (non-Microsoft accounts and skins)

The bot joins with an offline username (no Microsoft or Mojang account), so the
server has to be set up for it before Synth can enter the world:

- **`online-mode=false`** in `server.properties` (restart afterwards). With
  `online-mode=true` the server rejects the bot. Behind a proxy (Velocity or
  BungeeCord), set the same on the proxy: `online-mode` in `velocity.toml`,
  `online_mode` in BungeeCord's `config.yml`.
- **`enforce-secure-profile=false`** on 1.19.1 and newer, otherwise the server
  may refuse an offline client.
- **Whitelist** (only if `white-list=true`): `/whitelist add <bot name>`. The name
  is `MC_BOT_USERNAME` / `SYNTH_NAME`, at most 16 letters, digits or underscores.
- **No password-login plugins** (AuthMe, LimboAuth and similar) unless they
  exempt the bot. The bridge never sends `/login` or `/register`.

Recommended server-side plugins:

- **SkinsRestorer** (Paper, Spigot, Purpur, Velocity, BungeeCord): the recommended
  skin provider, works on offline-mode servers. Install it on the backend the bot
  joins.
- **SkinRestorer** by Lionarius (Fabric, Forge, NeoForge, Quilt): the mod
  equivalent for modded servers.
- **LuckPerms** (optional): if the `/skin` commands are ignored for the bot, grant
  its name the SkinsRestorer permissions or op it.

Without a skin plugin the bot keeps the default skin. See *Skin* below.

## Settings

| Key | Default | Purpose |
|-----|---------|---------|
| `MINECRAFT_SERVER_HOST` | `127.0.0.1` | Minecraft server host |
| `MINECRAFT_SERVER_PORT` | `44383` | Minecraft server port |
| `MINECRAFT_SERVER_VERSION` | *(empty)* | Protocol version to pin (e.g. `1.21.4`); empty auto-detects. Set it if the bridge log shows `No data available for version X`. **Highest supported: `1.21.11`.** |
| `MINECRAFT_BRIDGE_HOST` / `MINECRAFT_BRIDGE_PORT` | `127.0.0.1` / `8137` | Where the local bridge listens |
| `MINECRAFT_BRIDGE_RUN_AT_START` | off | Start the bridge at boot. By default it starts **on demand**, when she enters the world. |
| `MINECRAFT_BOT_USERNAME_OVERRIDE` | *(empty)* | The bot's name in the world; empty uses her own name |
| `MINECRAFT_KNOWN_PLAYERS` | `{}` | JSON of username to a short label, for people she should recognise |
| `MINECRAFT_SKIN_URL` | *(empty)* | A web address of a skin PNG (see *Skin*) |
| `MINECRAFT_SKIN_MODEL` | `classic` | `classic` (Steve) or `slim` (Alex) |
| `MINECRAFT_SKIN_COMMAND_TEMPLATES` | *(empty)* | Server commands that apply the skin, one per line, `{url}` and `{model}` replaced. Empty tries both built-in provider syntaxes. |

The settings that apply to every world (self-preservation, bases, quests, session
cooldown...) are the Vessel's, in its own settings page.

The extension gets its own folder for the bridge's log and state; the Minecraft server and
the loopback bridge are the only places it talks to, besides minecraft.wiki.

## `explore` (2026-11-05)

Offered next to `wander` (which stays: the motor tick and a model that wants one hop still use it). `explore` is the
core's walk (the Rift Vessel guide, "Exploration"): a chain of `goto` legs of 14-36 blocks (`GoalNearXZ`, range 3),
sized to last until the next prompt, that **goes on the way it was going** (a trek, not a circle: 82% of legs continue
the heading, against 67% without the habit), keeps 7+ blocks from hostile mobs, ends with `threat` when one comes close
(the survival reflex deals with it, not the walk), and says afterwards what it came across (entities, blocks of interest).
It is *blind*: the pathfinder says whether a place is reachable only by trying, so a `goto` that fails marks the place and
three in a row end the walk. While it runs `motor_step` stands back (`deliberate_action_in_flight`) and someone else's
chat interrupts it (the bot's own echo does not). It reads the bridge's `status` directly, never `get_world_state`: that
read consumes the "took damage" delta. **No Minecraft server was available: this is tested against a fake bridge only.**

## Blocks that cannot be broken

`mine` and `collect_block` do not keep trying a block that will not break. They refuse up front, with a clear
reason, when the game mode forbids it (`adventure` / `spectator`) or the block is unbreakable by nature
(bedrock, barrier, ... — not in `creative`, where those can be broken). After a dig they wait a moment
(`DIG_SETTLE_MS`) and re-read the cell: a server that protects the area (spawn protection, a claim or region
plugin) puts the block back, and mineflayer has by then already shown it as broken locally. A block restored
this way is remembered as *protected* for 10 minutes and skipped, and the next nearest block of that kind is
taken instead. When every nearby block of the requested kind is skipped, the action fails with `reason`
(`game_mode`, `unbreakable` or `protected`) and tells Synth to pick another block or area.

## Skin

**A real client-side skin upload is not possible for an offline-mode bot**: in offline auth
the skin is decided by the server (by username/UUID or a skin plugin), and Mineflayer
exposes only read-only skin data. The only way to give her a custom skin is a
**server-side skin provider**, and two are supported out of the box: the
[SkinsRestorer](https://skinsrestorer.net/) plugin (`/skin url <url>`) and the
[SkinRestorer](https://modrinth.com/mod/skinrestorer) mod by Lionarius
(`/skin set web <model> "<url>"`, the URL **must** be in double quotes).

Set `MINECRAFT_SKIN_URL` to a **direct link to a PNG** that the Minecraft **server** can
open (a page of a skin site is not a PNG), and `MINECRAFT_SKIN_MODEL`. At spawn the
connector runs every configured command in turn; the server accepts the one it understands
and ignores the rest, so both providers work. Changing the skin settings while she is in
the world applies the new skin at once.

If the skin does not appear: the connector logs `skin command sent: <command>` for each
attempt, which is **not** proof it was applied. Check that a skin provider is installed on
the server (without one every `/skin ...` is ignored), and that the server can reach the
URL (`curl -I <url>` from the server's network must return `200 OK`). Add an exotic
provider's command to `MINECRAFT_SKIN_COMMAND_TEMPLATES`. Then ask her to leave and enter
the world again.

## Bridge lifecycle

The bridge is **not** started at boot. It is launched the first time she enters the world
and stays up for the session; a bridge left by an earlier run is found and ended first, so
it cannot hold the port. Stopping the extension stops the bridge.

## Supported Minecraft versions

The bridge bundles **Mineflayer 4.37.1** (`minecraft-data` 3.111.0,
`minecraft-protocol` 4.x). The **highest Minecraft release it can join is
`1.21.11`** — this is also the bridge's default when no version is pinned.

Supported protocol versions (a Vanilla server on any of these works out of the
box): `1.7`, `1.8.8`, `1.9.4`, `1.10.2`, `1.11.2`, `1.12.2`, `1.13.2`, `1.14.4`,
`1.15.2`, `1.16.5`, `1.17.1`, `1.18.2`, `1.19`–`1.19.4`, `1.20`–`1.20.6`,
`1.21.1`, `1.21.3`–`1.21.6`, `1.21.8`, `1.21.9`, `1.21.11`.

> **A server newer than `1.21.11` will fail** with `No data available for
> version X`, because the bundled `minecraft-data` has no protocol tables for
> it yet. Run your world on `1.21.11` or older, or bump the bridge's Node
> dependencies (see the note at the end of **Troubleshooting**).

## Troubleshooting

### `No data available for version X` in the bridge log

If the bot reaches the server but disconnects with an error like
`No data available for version 26.2` (visible in the bridge log,
`bridge.log` in this extension's data folder), the server announced a
protocol version
that the bundled Mineflayer data doesn't recognise — this happens with very new
releases, snapshots, or some proxies/mods. Mineflayer's auto-detection then
fails.

**Fix:** set `MINECRAFT_SERVER_VERSION` (advanced setting) to a supported
version string close to your server, e.g. `1.21.4`, and reconnect. This pins the
protocol instead of relying on auto-detection. Leave it empty to restore
auto-detection.

> If your server is genuinely newer than the bridge's bundled data, you may also
> need to bump the `mineflayer` / `minecraft-data` versions in the bridge's
> `package.json` and reinstall.

## Scope

Offline auth only (no Microsoft/XBL). Advanced multiplayer sync is out of scope.

Full reference: `docs/rift_vessel.rst` in the SyntH repository.
