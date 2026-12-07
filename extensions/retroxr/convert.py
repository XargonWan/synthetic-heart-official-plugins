"""RetroXR: the wire, the verbs and the words (pure, no I/O).

RetroXR is a VR retro-gaming room (Godot). The mod ``xenu.synth_rift`` opens a WebSocket to
this extension when the player switches on the *Synthetic Heart Rift Summoner*. That socket IS
the embodiment: events flow in as perception events, her verbs flow out as ``action`` frames
and the mod answers each with an ``action_result``.

Wire protocol (JSON text frames, protocol 1)::

    mod  -> synth   {"type": "hello", "protocol": 1, "room": "...", "capabilities": [...]}
    mod  -> synth   (a mod that was welcomed before adds "resume": "<session>" to its hello)
    synth-> mod     {"type": "welcome", "session": "...", "resumed": false, "assets": {...}}
    mod  -> synth   {"type": "out"}              they stepped out of the capsule (with hello.early_summon the first
                                                 prompt, the ``summoned`` event, goes at the welcome, and a greeting made
                                                 for it is held by the mod until this moment)
    mod  -> synth   {"type": "bye"}              leaving on purpose: the session ends. A socket that just drops
                                                 does NOT end it: the Vessel waits out its disconnect grace and a
                                                 hello with "resume" picks it up (a room change, a lost network)
    mod  -> synth   {"type": "forget"}           clear the remembered chat; synth-> mod {"type": "forgotten", "ok": true}
    mod  -> synth   {"type": "event", "event_type": "chat", "summary": "...", "actor": "...",
                     "salience": 0.7, "data": {...}}
    mod  -> synth   {"type": "state", "state": {"position": {...}, "extra": {...}}}
    mod  -> synth   {"type": "audio", "id": 3, "format": "wav", "data": "<base64>", "actor": "player"}
    synth-> mod     {"type": "transcript", "id": 3, "ok": true, "text": "...", "reason": ""}
    synth-> mod     {"type": "action", "id": 7, "action": "say", "payload": {...}}
    mod  -> synth   {"type": "action_result", "id": 7, "ok": true, "detail": "", "data": {}}
    synth-> mod     {"type": "karada", "kind": "animation|audio|face|...", "payload": {...}}

**The body never plays.** No verb may write input to a game: the connector refuses anything outside
:data:`WORLD_VERBS` / the core set.

No ``core`` import: the extension talks to the Core only through the API (``synth_sdk``).
"""

from __future__ import annotations

import re
from typing import Any, Dict

from synth_sdk.exploration import explore_schema

ENVIRONMENT = "retroxr"
PROTOCOL_VERSION = 1
#: Where the mod connects: ``/x/official/retroxr/ws/rift``.
SOCKET_PATH = "rift"
HELLO_TIMEOUT_SEC = 10.0

# How long a `say` holds its text for the first sentence of its voice before the text goes alone.
_SAY_HOLD_SEC = 8.0
#: What she did lately, kept for the idle prompt: how many entries, and how long each may be.
_JOURNAL_MAX = 12
_JOURNAL_TEXT_MAX = 110
#: A resumed session gets no ``out`` frame: she counts as ready this long after the mod attached.
_RESUME_READY_SEC = 45.0
# How long the mod has to answer one action frame.
_ACTION_TIMEOUT_SEC = 20.0
# Verbs that take a while in the room (walking across it, a carry).
_LONG_VERBS = frozenset(
    {"move", "follow", "pick_up", "put_down", "hand_over", "sit", "combine", "operate"}
)
_LONG_ACTION_TIMEOUT_SEC = 90.0
#: How long "you just let go of X" stays in her prompt. Short on purpose: it says a hold ended, it is not a record
#: (the history keeps that), and a prompt must not carry what happened ten minutes ago.
_LET_GO_SEC = 60.0


def describe_hands(holding: str, let_go: str, let_go_age: float | None) -> str:
    """Pure: the line about her hands. What she holds, or that she holds nothing (and what she just let go of).

    ``let_go`` is the last thing she held and ``let_go_age`` seconds since she let go of it; past ``_LET_GO_SEC``
    (or with no such thing) the line says only that her hands are empty. A restart or an old history may say she
    holds something: this line is the current fact, so an empty hand is said as "not holding anything".
    """
    if holding:
        return f"You are holding {holding}."
    if let_go and let_go_age is not None and let_go_age <= _LET_GO_SEC:
        return f"Your hands are empty: you just let go of {let_go}."
    return "Your hands are empty: you are not holding anything."


#: Her ears: a clip the player recorded in the room (mod -> synth ``audio`` frame), read by the hearing engine.
#: The Core's web socket carries frames of at most 600 kB, so a clip is a few seconds of speech (about 14 s of 16 kHz
#: mono WAV); a longer one is answered with ``too_long`` and the player says it again in two parts.
MAX_AUDIO_BYTES = 420 * 1024
AUDIO_MIME = {
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
}

# The core set (shared by every world) that makes sense inside a room.
CORE_VERBS = frozenset(
    {"say", "move", "look", "use", "follow", "unfollow", "status", "combine"}
)

#: What ``follow`` and ``unfollow`` are in a room, in place of the generic text (which promises a target and a failure).
CORE_VERB_DESCRIPTIONS = {
    "follow": (
        "Follow the player around the {world} room: you keep walking to stay near them until you unfollow, stop, or "
        "go somewhere on your own. No target is needed (it is always the player). You are told if you cannot keep "
        "up: they are further than you may go from where you came in, or something is in the way."
    ),
    "unfollow": "Stop following the player. You stay where you are.",
}

# RetroXR's own verbs: bare names, exposed as ``vessel_retroxr_<verb>``.
WORLD_VERBS: Dict[str, Dict[str, Any]] = {
    "look_at": {
        "description": (
            "Turn toward something in the room: an object, a machine, or the player. Give "
            'its name as it appears in what is around you (or "player").'
        ),
        "required_fields": ["target"],
        "optional_fields": [],
        "security_level": "low",
    },
    "touch": {
        "description": (
            "Reach out and touch an object in the room, or the player's hand. "
            "This never presses a controller button: you do not play games."
        ),
        "required_fields": ["target"],
        "optional_fields": [],
        "security_level": "low",
    },
    "search": {
        "description": (
            "Look for something in the room: turn all the way round, and if it is not in front of you "
            "walk to other places and look again, for up to about a minute. You see only what a person "
            "in front of you would. You are NOT asked anything meanwhile: you are told afterwards, as a "
            "new event, whether you found it (and where) or looked everywhere and it is not here. Use it "
            "when something is not in what is around you, instead of guessing where it is."
        ),
        "required_fields": ["target"],
        "optional_fields": [],
        "security_level": "low",
    },
    "watch": {
        "description": (
            "Go to the TV (or another thing, with 'target') and watch it for a few seconds ('seconds', up to "
            "30). You are told afterwards what you saw there: whether it is on and, when the room can show "
            "it, a picture of the screen."
        ),
        "required_fields": [],
        "optional_fields": ["target", "seconds"],
        "security_level": "low",
    },
    "bring": {
        "description": (
            "Fetch an object for the player: find it (looking around if it is not in front of you), pick it up, "
            "walk to the player and hold it out in both hands. 'seconds' is how long you hold it out (a few "
            "seconds up to a minute; about half a minute if you give none) and 'say' is what you say as you do it, "
            "in your own words. You are told afterwards how it went: brought and taken, brought and not taken "
            "(you are still holding it), not found, or too heavy to carry."
        ),
        "required_fields": ["target"],
        "optional_fields": ["seconds", "say"],
        "security_level": "low",
    },
    "stop": {
        "description": "Stop what you are doing: walking, following, looking, fetching, watching.",
        "required_fields": [],
        "optional_fields": [],
        "security_level": "low",
    },
    "pick_up": {
        "description": (
            "Walk up to a small object and pick it up in both hands so you can carry it (not furniture). "
            "You hold one object at a time. The player may take it from your hands. You are told afterwards "
            "that you are holding it."
        ),
        "required_fields": ["target"],
        "optional_fields": [],
        "security_level": "low",
    },
    "put_down": {
        "description": (
            "Let go of what you are holding. Without a target it goes in front of you, on whatever is under your "
            "hands (a table, the floor). With a target (a table, a shelf, a seat) you walk up to it and set what you "
            "hold on its top. You are told where it ended up, or why it could not be set there (you are still "
            "holding it then)."
        ),
        "required_fields": [],
        "optional_fields": ["target"],
        "security_level": "low",
    },
    "hand_over": {
        "description": (
            "Walk to the player and hold what you are carrying out in both hands so they can take it. 'seconds' is "
            "how long you hold it out (a few seconds up to a minute; about half a minute if you give none). 'say' is "
            "what you say as you do it, in your own words. You are told afterwards whether they took it. If they do "
            "not, you are still holding it: what to do then is yours to decide."
        ),
        "required_fields": [],
        "optional_fields": ["seconds", "say"],
        "security_level": "low",
    },
    "operate": {
        "description": (
            "Work a machine with your hands: switch a TV or a console on or off, turn its volume or channel, "
            "rewind or eject a tape, put a cartridge or tape in. 'interaction' is what to do, in your own words "
            "(turn on, volume up, eject); 'target' is the machine. You walk up to it first and are told what came "
            "of it, read back from the machine. You cannot play a game with it."
        ),
        "required_fields": ["interaction"],
        "optional_fields": ["target", "with"],
        "security_level": "low",
    },
    "sit": {
        "description": "Sit on a seat or a surface in the room; 'stand' as the target stands you up.",
        "required_fields": ["target"],
        "optional_fields": [],
        "security_level": "low",
    },
    "emote": {
        "description": (
            "Play an animation from your skin: for example wave, laugh, think, "
            "greet. The animation must exist in your skin; unknown names are ignored."
        ),
        "required_fields": ["name"],
        "optional_fields": [],
        "security_level": "low",
    },
    "inspect": {
        "description": (
            "Go over to an object or machine and look at it closely, the way a person would: you walk up "
            "to it, and if it is small enough to lift (a cartridge, a console, a tape) you pick it up and "
            "study it in your hands; if it is too big or fixed (a TV, a wardrobe) you stand in front of it. "
            "You are told afterwards what it is and whether it is switched on, and whether you are holding "
            "it now (put_down or hand_over when you are done with it; looking closely at a second thing sets "
            "the first one down). You can reach a good two metres, so a thing on a table is fine: you do "
            "not need to be able to walk right up to it. If the result says you could not get within "
            "reach, read why before trying again. Give its name as it appears in what is around you."
        ),
        "required_fields": ["target"],
        "optional_fields": [],
        "security_level": "low",
    },
}

# Verbs of Synth's own, never sent to the mod: they keep what she WANTS (the Goals plugin, through the Goals API), not
# what her body does. Always offered, whatever the mod declared.
LOCAL_VERBS: Dict[str, Dict[str, Any]] = {
    "set_goal": {
        "description": (
            "Decide, in your own words, something you want to do here for a while, and keep it in mind: look "
            "closely at a machine, find out what is in the room, watch a game, tidy up, keep the player company. "
            "Nobody gives you this and nothing is on a list: it is only what you feel like doing. Put it in "
            "'description'. It stays your aim until you finish it or change your mind, so your next quiet moment "
            "starts from it instead of from nothing. Choosing a new one lets go of the old."
        ),
        "required_fields": ["description"],
        "optional_fields": ["note"],
        "security_level": "low",
    },
    "update_goal": {
        "description": (
            "Look back at the aim you set yourself: jot a 'note' on how it is going in your own words, set "
            "'status' to 'done' when you feel you have done it or 'abandoned' if you have lost interest. You are "
            "the judge of your own progress."
        ),
        "required_fields": [],
        "optional_fields": ["note", "status"],
        "security_level": "low",
    },
}

# `explore` is Synth's own too: the Core decides where to go and when to stop (synth_sdk.exploration) and asks the body
# for one thing at a time. Offered as every world offers it.
LOCAL_VERBS["explore"] = explore_schema(
    "You stop for a few seconds at things you have not looked at yet; the walk is not limited to the part of the room "
    "you can see from here."
)

# Verbs the CORE sends the mod to build a walk. They are never offered to the model and never accepted from it:
# `survey` answers what can be walked to and what is out of sight, `look_around` turns on the spot and names what comes
# into view. The mod declares them in `hello.verbs`; without `survey` the walk is blind (see ExplorationPolicy).
INTERNAL_VERBS = frozenset({"survey", "look_around"})


#: What a mod that says nothing about it (an old one) is taken to do.
DEFAULT_DECLARED = frozenset({"say", "move", "look", "status", "emote"})


SENTENCE_END = re.compile(r"(?<=[.!?\u2026\u3002\uff01\uff1f])\s+")
EXPRESSION_TAG = re.compile(r"\[em(?:_([a-z_]+))?(?::([0-9.]+))?\]")


def split_sentences(text: str, min_chars: int = 12) -> list[str]:
    """Best-effort split at sentence ends, for speaking a long answer clip by clip. A fragment shorter than
    ``min_chars`` joins its neighbour, so a lone "Ok." is not a clip of its own."""
    raw = [s.strip() for s in SENTENCE_END.split(text.strip()) if s.strip()]
    if len(raw) <= 1:
        return raw
    merged: list[str] = []
    buffer = ""
    for piece in raw:
        buffer = f"{buffer} {piece}".strip() if buffer else piece
        if len(buffer) >= min_chars:
            merged.append(buffer)
            buffer = ""
    if buffer:
        if merged:
            merged[-1] = f"{merged[-1]} {buffer}"
        else:
            merged.append(buffer)
    return merged


def strip_expression_tags(text: str) -> str:
    """What is said, without the ``[em_*]`` face tags: a caption in a speech bubble carries none."""
    return " ".join(EXPRESSION_TAG.sub("", text).split())


def journal_line(
    verb: str, payload: Dict[str, Any] | None, ok: bool, detail: str | None
) -> str | None:
    """One thing she did, for the idle prompt. ``status`` reads a number and is not something she did."""
    if verb == "status":
        return None
    payload = payload if isinstance(payload, dict) else {}
    if verb == "say":
        what = f'said "{str(payload.get("text") or "").strip()}"'
    elif verb == "combine":
        item = str(payload.get("item") or payload.get("with") or "").strip()
        target = str(payload.get("target") or payload.get("name") or "").strip()
        what = (
            f"combine {item} with {target}".replace("  ", " ").strip()
            if item
            else f"combine {target}".strip()
        )
    else:
        target = str(payload.get("target") or payload.get("name") or "").strip()
        what = f"{verb} {target}".strip()
    if not ok:
        what += f" (did not work: {detail or 'no reason given'})"
    return what


def describe_surroundings(
    state: Dict[str, Any], let_go: str, let_go_age: float | None, emotes: list[str]
) -> str:
    """What she can see around her, in words, for "what do you want to do?"."""
    entities = [
        e
        for e in ((state.get("extra") or {}).get("entities") or [])
        if isinstance(e, dict)
    ]
    lines: list[str] = []
    player = next((e for e in entities if e.get("type") == "player"), None)
    if player:
        lines.append(
            f"The player is {player.get('side', 'near you')}, {float(player.get('distance', 0)):.1f} m away."
        )
    else:
        lines.append("You cannot see the player.")
    things = [e for e in entities if e.get("type") != "player"]
    if things:
        lines.append("Around you:")
        for e in things[:12]:
            label = str(e.get("label") or e.get("name") or "something")
            extra = []
            if e.get("systemid"):
                extra.append(f"a {e['systemid']} machine")
            if e.get("powered") is True:
                extra.append("switched on")
            elif e.get("powered") is False:
                extra.append("switched off")
            suffix = f" ({', '.join(extra)})" if extra else ""
            lines.append(
                f"- {label}{suffix}, {e.get('side', 'near you')}, {float(e.get('distance', 0)):.1f} m"
            )
    else:
        lines.append("There is nothing else near you.")
    lines.append(describe_hands(str(state.get("holding") or ""), let_go, let_go_age))
    if (state.get("extra") or {}).get("following"):
        lines.append("You are following the player.")
    if emotes:
        lines.append("Animations you can play: " + ", ".join(emotes) + ".")
    return "\n".join(lines)
