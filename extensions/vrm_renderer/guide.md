# VRM avatar renderer

Draws the synth's avatar (a VRM model with Mixamo animations) in the chat page. It is what
turns the Karada state (her animation, face, expression and voice) into the 3D view.

- **Installed by default.** Without it the chat page has no 3D environment: the chat works,
  and the Karada state server keeps running for anything else that listens (the RetroXR mod,
  a client of the Karada API).
- **Permissions.** It runs as part of the WebUI page, so it asks for `ui.renderer` and
  `web.origin` besides `web.static`. Only allow a renderer you trust.
- **The skin** (which model to show) is chosen in the Skins tab of the Core; this extension
  only draws it.
- After installing or removing it, **reload the page**.
