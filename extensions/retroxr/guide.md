# RetroXR Rift

Lets Synth step into a **RetroXR** room (the VR retro-gaming room, Godot) through the
**Synthetic Heart Rift Summoner**, an object the RetroXR mod `xenu.synth_rift` adds to
the room. Switch the Summoner on and the mod opens a WebSocket to this server; Synth
moves in the room, speaks, looks at objects and screens, is touched, and can pick things
up or hand them to the player.

**Synth does not play.** No verb writes input to a game console; the connector refuses
anything outside its declared verbs.

## What you need

This extension is the **SyntH side**. The mod is a separate product that is **not** installed
with it (and installing the mod does not install this): get it from either place and keep it
up to date there.

- mod.io: <https://mod.io/g/retroxr/m/synthetic-heart-rift>
- source and releases: <https://github.com/XargonWan/Synthetic_Heart_RetroXR_MOD>
- RetroXR itself: <https://github.com/RetroXR/RetroXR>

## Enabling

1. Turn on the **Rift Vessel** and **Goals** (Plugins tab, Core components: the Vessel needs Goals)
   and install this extension.
2. In RetroXR, install and enable the `xenu.synth_rift` mod, spawn the Summoner, and
   enter this server's address (and token, if the WebUI has one) in its settings. The mod's
   socket is `/x/official/retroxr/ws/rift` (the mod adds the path itself).
3. Switch the Summoner on. Synth enters; switching it off (or leaving the room) ends the
   session and writes the usual single recap.

## Wire protocol (protocol 1)

`/x/official/retroxr/ws/rift`, JSON text frames, the same token gate as the WebUI.

| direction | frame |
|---|---|
| mod → Synth | `hello {protocol, room, capabilities, animations, verbs, resume?}` (first frame) |
| Synth → mod | `welcome {session, resumed, assets}` or `error {code, message}` |
| mod → Synth | `event {event_type, summary, actor, salience, data}` |
| mod → Synth | `state {state: {position, holding, extra}}`; `extra.body = {settled, busy, speaking}` says whether her body is done with what it was told to do (sent at once when `settled` changes; a mod that omits it counts as settled); `extra.following` says she is following the player |
| Synth → mod | `action {id, action, payload}` → mod answers `action_result {id, ok, detail, data}` |
| mod → Synth | `request_assets {animations: [...]}` → Synth answers `assets {assets}` |
| mod → Synth | `audio {id, format, data, actor}` (the player's voice, base64, `wav`/`ogg`/`mp3`/`flac`, about 420 kB at most) → Synth answers `transcript {id, ok, text, reason}` |
| mod → Synth | `out` (they stepped out of the capsule), `bye` (leaving on purpose), `forget` (clear the remembered chat → `forgotten {ok}`) |
| Synth → mod | `karada {kind, payload}`: her animation, voice, face and presence follow the avatar |

A socket that just drops does **not** end the session: the Vessel waits out its disconnect
grace, and a `hello` with `resume: "<session>"` picks it up again (a room change, a lost network).

`assets` carries `name` (what the current persona is called), and describes the **body**: the
active skin's VRM model and the animations the world named, resolved by name. The mod
downloads the files from `/skins/...` and uses `/api/karada/assets/manifest` to skip what it
already has. Nothing is pushed unasked.
