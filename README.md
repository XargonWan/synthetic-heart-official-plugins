# SyntH official extensions

The official extension repository of [Synthetic Heart](https://github.com/xargonwan/synthetic_heart)
(SyntH): a **catalog** of extensions, each published as its own `.zip` asset of a
**rolling GitHub release**. It is what the Plugins > Catalog of a SyntH installation reads,
and what a fresh installation installs its defaults from.

| Extension | What it does | Installed by default |
| --- | --- | --- |
| `official/openai_api` | An OpenAI-compatible API (`/v1/chat/completions`, SSE streaming) | yes |
| `official/telegram_bot` | Telegram bot interface | yes |
| `official/fluxer` | Fluxer (Discord-compatible) interface | yes |
| `official/zen` | Registers the Zen LLM Engine endpoint | yes |
| `official/telegram` | Telegram **user account** (login from the WebUI, voice and video calls) | no (162 MB) |
| `official/protocol_harmony` | Harmony AI Cloud protocol for external endpoints (model catalogue, TTS, STT) | yes |
| `official/protocol_fish` | Fish Audio protocol for external endpoints (cloud TTS and voices) | yes |
| `official/vox_kitten` | KittenTTS local voice (ONNX on the CPU, eight voices; the model is fetched on first use) | yes |
| `official/auris_vosk` | Vosk local speech recognition (offline, CPU; the model of your language is fetched on first use) | yes |
| `official/skin_miku` | Hatsune Miku skin (VRM by rurune; files only, shown in the Skins tab; see its `readme.txt` for the model's terms) | no |
| `official/skin_riko` | Riko skin (VRM by Little Forest; files only, shown in the Skins tab) | no |
| `official/discord` | Discord bot interface: servers, channels, threads, DMs, files, replies, reactions, voice channels and calls, classic or held by a Live engine such as `gemini_live` | no |
| `official/matrix` | Matrix interface (rooms, threads, replies, files) | no |
| `official/radio_host` | AzuraCast Radio DJ: the synth speaks between songs on your station (needs ffmpeg) | no |
| `official/retroxr` | **Experimental.** RetroXR Rift Vessel: the synth steps into a RetroXR VR room through the Rift Summoner of the `xenu.synth_rift` mod (needs the Rift Vessel and Goals) | no |
| `official/minecraft` | **Experimental.** Minecraft Rift Vessel: the synth lives in a Minecraft world as a Mineflayer bot, with her goals, bases and quests kept by the Vessel (Node.js and the bridge's packages are fetched by SyntH at install; needs the Rift Vessel and Goals) | no |

## Releases

There is no release per update. Each branch has **one rolling release** whose tag moves to
the newest commit and whose assets are replaced:

| Branch | Release tag | |
| --- | --- | --- |
| `develop` | `latest-develop` | pre-release |
| `main` | `latest` | |

A release holds:

```
official-<name>.zip    one extension (a zip with its code and libraries; the version is its manifest's newest changelog entry)
synth-repo.json        the catalog: every extension with its version, SHA-256, size, platform, capabilities
synth-repo.json.sig    the Ed25519 signature over the exact bytes of the catalog
```

The version of an extension is its own (the newest `[[changelog]]` entry of its `synth-extension.toml`, inside the zip, and in the
catalog); the release does not carry one.

## Use it

SyntH adds this repository by itself the first time its extension runtime starts. By hand:

```bash
python -m core.extensions.cli repo add official github:XargonWan/synthetic-heart-official-plugins \
    --kind github --branch latest-develop --trusted \
    --key "$(curl -sL https://raw.githubusercontent.com/XargonWan/synthetic-heart-official-plugins/develop/public.key)"
python -m core.extensions.cli install official/telegram --grant
```

(`--branch` is the release tag: `latest` for the `main` channel.) Check the key against the
fingerprint before trusting it:

```
public key   cRgFJxeqnbfGN+CPSeXhINTQr7z7SxNCdYtzrNObXGY=
fingerprint  842730d171b5bef38249c0a1b76945e0
```

A package is verified against the signed catalog before it is unpacked, so GitHub does not
have to be trusted; and installing it **grants nothing**: the operator grants what the
manifest declares.

**Platforms.** Packages that carry native libraries are built for one platform, and the
catalog says which (`linux-x86_64-py312`, the platform of SyntH's image).

## The pipeline

`.github/workflows/publish.yml` builds and publishes on every push to `develop` or `main`
(and on `workflow_dispatch` or a `core-updated` repository dispatch). A pull request only
builds, unsigned.

1. It checks out the SyntH repository (`XargonWan/synthetic_heart`): the packer is
   `core/extensions`, and the gateway the tests run against is there too. The extensions' sources are
   `extensions/` here.
2. It runs the extensions' tests in SyntH's environment (each extension's own are in its
   `tests/` folder; `ext_tests/` holds only what spans several extensions):
   `cd $SYNTH_CORE && uv run pytest -c <this repo>/pytest.ini --rootdir <this repo> <this repo>`.
3. `scripts/build_release.sh` packs every extension with its
   libraries and writes the signed catalog.
4. `scripts/verify_release.py` refuses to go on unless the catalog verifies with this
   repository's `public.key` and every file matches it.
5. It moves the rolling tag to the commit, creates or updates the release, uploads the
   assets (replacing the old ones; `scripts/prune_release.py` deletes those no longer built).

**Set up once** (repository settings):

| What | Value |
| --- | --- |
| Secret `SYNTH_PUBLISHER_KEY` | the publisher key file, as it is (the PEM) or base64 (`base64 -w0 ~/.config/synth/publisher.key`) |
| Variable `SYNTH_CORE_REF` (optional) | the SyntH ref to build from, for example `refactor/plugin-system` until it is merged; default `develop` / `main` |
| Secret `MODIO_ACCESS_TOKEN` | a mod.io token with the *write* scope, see [mod.io](#modio) |
| Variables `MODIO_API_URL`, `MODIO_GAME_ID` (optional) | default: the game's own address and id (14888) |

The publisher key is the one secret here: keep it out of every repository and back it up. A
lost or leaked key means every installation must be told about a new one.

Locally: `SYNTH_CORE=~/gits/Synthetic_Heart scripts/build_release.sh` writes `dist/`.

## mod.io

The same extensions are published on the game's page, **https://mod.io/g/synthetic-heart**, one
mod per extension (`official/zen` is `official-zen`). The release above stays the signed,
official channel; mod.io is where people find them, and **where anybody can publish their own**.

### Publishing from the pipeline

After the release is published, every run (a push to `develop` or `main`, or a manual one, where
**modio** is ticked by default and can be unticked) also runs `scripts/publish_modio.py dist`.
Mind that `develop` is public too: a version bumped there is live on mod.io at once, until the repository variable `MODIO_PUBLISH_DEVELOP` is set to `false` (do it when `develop` is merged into `main`: from then on only `main` goes to mod.io).
For each package it:

- **creates** the mod the first time (name, summary and description from the manifest and
  `guide.md`, a 16:9 picture made from the icon, or a skin's preview, the category tags);
- **uploads the zip as the active file** when the version (the newest `[[changelog]]` entry of
  the manifest) is not the live one: a version already on mod.io is never replaced, so, as for
  the release, **add a changelog entry with a higher version** for any change that ships. The
  notes of that entry become the file's changelog on mod.io and "What is new" on the page, and
  the hash of the package's source files travels in the file's metadata. The same version with
  other source files is reported as a warning, not uploaded (a rebuild whose bundled libraries
  differ is not a change);
- rewrites the profile (description, capabilities shown, tags) with that new version.

```bash
# what it would do, changing nothing (a read-only key is enough)
MODIO_API_KEY=<the game's key> uv run --no-project --with httpx --with pillow --with markdown \
    python scripts/publish_modio.py dist --dry-run
# the real thing
MODIO_ACCESS_TOKEN=<token> uv run --no-project --with httpx --with pillow --with markdown \
    python scripts/publish_modio.py dist [--only official/zen]
```

**Set up once.** Writing needs an account's OAuth 2 token (the game's API key only reads): on your
mod.io account's *API access* page create an access token with the **write** scope and store it
as the repository secret `MODIO_ACCESS_TOKEN`. The account that owns the token owns the mods. It
lasts one year at most: a run that answers `401` says so, make a new one. Publishing is under the
[mod.io terms](https://mod.io/terms), which every description links to.

**Files over 100 MB** (`vox_kitten`, `telegram`) go up in one request, which mod.io takes up to
500 MB; its multipart session API is not used.

**When the firewall refuses a file.** mod.io sits behind Cloudflare, which inspects the request
and, for some packages, answers `403` with a "you have been blocked" HTML page (not mod.io's
own JSON). The cause is the package: it is stored uncompressed, so its Python sources travel as
plain text, and a stretch of an ordinary library (`current_task(` in `anyio`) matched one of the
firewall's rules. The script first sends the plain file; on that kind of 403 it sends the same zip
**inside a compressed zip**. The file's metadata carries the package's own `sha256` and `size`, and
the Core's mod.io repository takes the package out of the wrapper and checks the SHA-256 (the
same as in the release), so what is installed is the same package either way. A 403 that is
mod.io's own (a restricted account, say) is not retried.

### Categories

mod.io shows a mod under the **tags** the game defines. The script derives them from what the
manifest `provides`, so an extension needs to declare nothing, and a third party's is classified
the same way:

| Tag | When | Official extensions |
| --- | --- | --- |
| `interface` | provides a user-facing interface (chat platform, API) | `discord`, `fluxer`, `matrix`, `openai_api`, `telegram`, `telegram_bot` |
| `engine` | an engine kind, an endpoint, or a wire protocol for external endpoints | `auris_vosk`, `protocol_fish`, `protocol_harmony`, `vox_kitten`, `zen` |
| `skin` | provides skins | `skin_miku`, `skin_riko` |
| `riftvessel` | provides a Rift Vessel connector | `minecraft`, `retroxr` |
| `karada` | subscribes to Karada's frames (draws or carries the avatar: VRM, Inochi2D adapters to come) | none yet |
| `generic` | anything else: a page, a window, actions | `radio_host` |
| `grillo` | a G.R.I.L.L.O. plugin: no extension can be one yet | none |

A tag the game does not define is left off with a warning (the script reads the game's list
every run). **Tags are defined in the game's mod.io dashboard**, not through the API, so the
maintainers keep that list in step with this table. A mod whose tags differ from its manifest is
corrected on the next run.

### For other developers: publish your own

Anybody can put an extension on the game page. SyntH users add the page once, in
**Plugins > Repositories > Add mod.io** (no address to type: the game is one), and everything
published shows up in their Catalog.

1. Build your package (the [template](#start-from-the-template) does it) and run
   `scripts/publish_modio.py` on the directory that holds `synth-repo.json` and your zip, with
   your own token. Run it again after each version bump: it creates the mod first, then
   updates it. It reads everything from the package, so it needs nothing from this repository.
2. What makes a mod an extension for SyntH is the **file's metadata**: a JSON object with the
   `id`, `version`, `sha256` and `size` of the zip, `core_api`, `platform` and `capabilities`. The script
   writes it. A zip uploaded by hand on the website has none, and SyntH does not list it.
3. Rules the Core's mod.io repository applies: the namespace **`official/` is reserved** (the
   official extensions are installed from the signed official repository); the **first**
   publisher of an extension id keeps it (a later mod with the same id is ignored); and nothing
   from mod.io is trusted: it is signed by nobody, so SyntH asks for a confirmation on every
   install, the SHA-256 in the metadata only proves the file is the one listed, and installing
   grants nothing (the operator grants the capabilities the manifest declares).

## Writing an extension

The rules an extension (and an agent writing one) must keep are in [AGENTS.md](AGENTS.md).

### Screenshots

An extension can ship a `screenshots/` folder in its own directory (`.png`, `.jpg`, `.webp` or
`.gif`, at most 8, each at most 2 MB). The catalog shows them in file-name order (`01-main.png`,
`02-settings.png`, ...), before the extension is installed. The release carries each one as an
asset next to the package; the signed catalog lists them with their SHA-256.

### Start from the template

The `template` branch of this repository is a complete, empty repository for **your own**
extensions: a commented sample extension (`extensions/hello/`), tests, scripts to test and
install locally, a publishing workflow and its own README with the full instructions. It has
no shared history with this branch, so clone it as the `main` of a new repository:

```bash
git clone --branch template --single-branch \
    https://github.com/XargonWan/synthetic-heart-official-plugins.git my-synth-extensions
cd my-synth-extensions
rm -rf .git && git init -b main && git add . && git commit -m "chore: start from the SyntH extension template"
git remote add origin git@github.com:YOU/my-synth-extensions.git && git push -u origin main
```

To contribute to **this** repository instead, branch from `develop` and add your folder to
`extensions/`; the build and the tests find it by themselves (add its id to `defaults.txt` only if a fresh SyntH should install it).

### Ask a coding agent to write one

Open your agent in the repository (the template's or this one) and give it a prompt like
this, filling in the paragraph about what the extension does:

> Read `AGENTS.md` and the SyntH platform documentation in `<SyntH checkout>/docs/plugin_platform/`
> (`extension_developer_guide.rst`, `extension_runtime.rst`) and the SDK in
> `<SyntH checkout>/synth_sdk/runtime.py`. Then create a new SyntH extension
> `yourname/<name>` in `extensions/<name>/`, starting from `extensions/hello/` (or, here,
> the official extension closest to it).
>
> **What it should do:** <what service or device it connects to, what a person sees in SyntH,
> which settings it needs (and which are secret), which messages or events it sends or receives>.
>
> **Rules:** follow `AGENTS.md` to the letter. Never import `core`, `plugins`, `interface` or
> `engines`; use only `synth_sdk` and the libraries you bundle in `[python] requirements`.
> Declare only the capabilities you really use. If the API cannot do what is needed, stop and
> tell me which API is missing instead of working around it.
>
> **Deliver:** the manifest (id, version `0.1.0`, `experimental = true`, `[config.*]` for each
> setting, `sensitive = true` for secrets), `ext_main.py`, the pure parts in `convert.py`, a
> `guide.md` for the person installing it, an `icon.svg`, and tests in its own `tests/` folder: a real
> extension process behind the real gateway and a **fake of the outside service**. Run the
> tests until they are green, prove at least one test can fail by breaking the code, and build
> the package. Report what you could not verify.

### Test it locally, without publishing

You need a SyntH checkout (`SYNTH_CORE`, default `../Synthetic_Heart`, after `uv sync` in it).

1. **Tests.** They run a real extension process behind the Core's real gateway:

   ```bash
   cd $SYNTH_CORE && DB_HOST=127.0.0.1 DB_PORT=1 uv run pytest -c <this repo>/pytest.ini \
       --rootdir <this repo> <this repo> -k myextension
   ```

2. **A local repository.** `scripts/build_release.sh` writes `dist/` (one zip per extension and
   the catalog; unsigned unless you have a publisher key). A directory is a repository:

   ```bash
   SYNTH_CORE=~/gits/Synthetic_Heart scripts/build_release.sh
   cd $SYNTH_CORE
   SYNTH_EXT_ROOT=/tmp/try uv run python -m core.extensions.cli repo add mine <this repo>/dist --kind local --unsigned --trusted
   SYNTH_EXT_ROOT=/tmp/try uv run python -m core.extensions.cli install yourname/myextension --grant
   ```

   `SYNTH_EXT_ROOT` is a throwaway runtime root, so a running SyntH is untouched.
3. **In a running SyntH.** Add the same folder in **Plugins > Repositories** (path as location,
   public key empty, **Trusted** ticked). In Docker the path must exist in the container: mount
   `dist/` with a `docker-compose.override.yml` (`volumes: - /abs/path/dist:/local-repo:ro` on
   the `synth` service) and use `/local-repo`. Then **Catalog > Install**, grant what the
   manifest declares, and read its log lines in **Logs**.

   Edit loop: change the code, **bump `version`** (an installed version is never replaced by
   the same number), rebuild, **Update**; **Roll back** returns to the previous version.

The template's README walks through all of this, including publishing your own signed catalog.

## Other repositories

Scarlet-Raine's extensions (the Stage and the Dashboard) are in their own repository,
[synthetic-heart-raine-plugins](https://github.com/XargonWan/synthetic-heart-raine-plugins), signed
with its own key. SyntH adds it by itself at the first start; it is not an official repository and
can be removed.
