"""The viewer's source, checked as text (no browser): the guards and wiring the avatar view
relies on. These were the Core's tests while the viewer was part of the chat page."""

from __future__ import annotations

import re
from pathlib import Path

VIEWER = Path(__file__).resolve().parents[1] / "web" / "vrm-viewer.mjs"


def test_the_viewer_imports_its_helpers_from_its_own_folder() -> None:
    """It is served from /x/official/vrm_renderer/: an absolute /js/ import of a helper would
    reach for a Core file that no longer exists."""
    web = VIEWER.parent
    for name in ("vrm-viewer.mjs", "vrm-animation-engine.mjs", "loadMixamoAnimation.js"):
        text = (web / name).read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.startswith("import ") or line.startswith("} from "):
                assert "'/js/" not in line, f"{name}: {line}"
    for helper in ("AnimationUtils.js", "loadMixamoAnimation.js", "mixamoVRMRigMap.js", "vrm-animation-engine.mjs"):
        assert (web / helper).is_file()


def test_the_viewer_takes_the_stage_the_core_keeps() -> None:
    text = VIEWER.read_text(encoding="utf-8")
    assert "getElementById('vrm-canvas')" in text
    assert "'.home-vrm'" in text


def test_raycast_global_is_window_scoped() -> None:
    txt = VIEWER.read_text(encoding="utf-8")
    assert "window.__synthRaycastTargets" in txt
    assert not re.search(r"(?<!window\.)\b__synthRaycastTargets\s*=", txt)


def test_the_debug_and_archive_windows_are_the_cores_modules() -> None:
    txt = VIEWER.read_text(encoding="utf-8")
    assert "attachHeaderTools('debug', winbox, [" not in txt
    assert "/js/debug-window.mjs" in txt
    for legacy_marker in (
        "panel.id = 'archive-panel'",
        "#archive-header",
        "archive-minimize",
        "archive-list",
        "archive-footer",
    ):
        assert legacy_marker not in txt, legacy_marker
    assert "/js/archive-window.mjs" in txt


def test_the_loading_overlay_is_wired_at_success_and_error() -> None:
    mjs = VIEWER.read_text(encoding="utf-8")
    assert "_hideVrmLoadingOverlay" in mjs and "_showVrmLoadingOverlay" in mjs
    assert "vrm-loading-name" in mjs
    assert mjs.count("_hideVrmLoadingOverlay()") >= 2


def test_resize_handles_respect_the_draggable_title_bar() -> None:
    viewer_content = VIEWER.read_text(encoding="utf-8")
    assert "function createResizeHandlesForElement" in viewer_content
    assert "headerEl.style.zIndex" in viewer_content
    assert "ev.stopPropagation" in viewer_content
    assert (
        "chatTitleBar.addEventListener('mousedown'" in viewer_content
        or 'chatTitleBar.addEventListener("mousedown"' in viewer_content
    )
    assert "chatTitleBar.style.zIndex" in viewer_content
    assert "__synth_active_interaction" in viewer_content
    assert "pointerdown'" in viewer_content or 'pointerdown"' in viewer_content


def test_the_camera_gaze_lock_of_a_video_call_holds() -> None:
    viewer = VIEWER.read_text(encoding="utf-8")
    assert "__synthSetCameraGazeLock" in viewer
    assert "if (__synthFollowMouse.lockCamera) return;" in viewer


def test_the_render_loop_offers_each_frame_to_the_call_camera_tap() -> None:
    viewer = VIEWER.read_text(encoding="utf-8")
    render = viewer.index("renderer.render(scene, camera);")
    assert "window.__synthFrameTap(renderer.domElement)" in viewer[render : render + 400]


def test_webui_emits_animation_events():
    module_text = (VIEWER).read_text(
        encoding="utf-8"
    )
    assert "synth_animation_state_updated" in module_text, (
        "synth_animation_state_updated event not found in active VRM viewer module"
    )
    assert "synth_animation_lipsync_changed" in module_text, (
        "synth_animation_lipsync_changed event not found in active VRM viewer module"
    )


def test_webui_supports_vrm1_expression_manager_fallback():
    html = (VIEWER).read_text(
        encoding="utf-8"
    )
    assert "expressionManager" in html
    assert "_getFaceController" in html
    assert "kind: 'vrm1'" in html


def test_debug_minimize_tool_present_in_vrm_viewer():
    """vrm-viewer should delegate to the consolidated debug module, not contain legacy inline implementation."""
    from pathlib import Path

    p = VIEWER
    assert p.exists(), f"File not found: {p}"
    txt = p.read_text(encoding="utf-8")
    # Ensure the legacy inline implementation is not present and the module loader is used instead
    assert "attachHeaderTools('debug', winbox, [" not in txt, (
        "Legacy attachHeaderTools for debug still found in vrm-viewer.mjs"
    )
    assert (
        "/js/debug-window.mjs" in txt
        or "/res/synth_webui/js/debug-window.mjs" in txt
        or "debug-window.mjs" in txt
    ), "vrm-viewer.mjs should reference debug-window.mjs loader"


def test_viewer_has_closeup_and_full_framing_modes() -> None:
    viewer = VIEWER.read_text(encoding="utf-8")
    assert "fitCloseupFraming" in viewer
    assert "mode === 'closeup'" in viewer
    assert "aspect >= 1 && mode !== 'full'" in viewer


def test_webui_structured_transition_guards_present() -> None:
    content = VIEWER.read_text(encoding="utf-8")
    assert "preserveLocalStructuredPlayback" in content
    assert "_queueTransitionAfterStructuredOutro" in content
    assert "_consumeQueuedTransitionAfterStructuredOutro" in content
    assert "queued for finished outro crossfade" in content


def test_webui_startup_idle_before_preload() -> None:
    """_ensureBaseIdle must be called BEFORE preloadAllAnimations to prevent
    T-pose during the preload timeout window (e.g. write animation timing out)."""
    content = VIEWER.read_text(encoding="utf-8")
    # Use the unique comment markers placed at the specific startup context
    idle_marker = "Bootstrap the base idle FIRST"
    preload_marker = "NOTE: done AFTER bootstrapping base idle"
    idle_pos = content.find(idle_marker)
    preload_pos = content.find(preload_marker)
    assert idle_pos != -1, f"'{idle_marker}' marker not found"
    assert preload_pos != -1, f"'{preload_marker}' marker not found"
    assert idle_pos < preload_pos, (
        "_ensureBaseIdle bootstrap comment must appear before preloadAllAnimations comment"
    )


def test_webui_queued_transition_clears_state_before_microtask() -> None:
    """When a queued transition fires after outro, state must be cleared BEFORE the
    Promise micro-task so _startActionInternal does not see a stale structured action
    (which would cause a permanent deadlock)."""
    content = VIEWER.read_text(encoding="utf-8")
    queued_block_start = content.find(
        "Starting queued transition after structured outro"
    )
    assert queued_block_start != -1
    # Find the Promise.resolve().then block after the queued transition log
    promise_pos = content.find("Promise.resolve().then", queued_block_start)
    assert promise_pos != -1
    # Extract the code between these two positions
    between = content[queued_block_start:promise_pos]
    # All three critical state clears must appear BEFORE the Promise.resolve().then call
    assert "currentActionPhase = null" in between, (
        "currentActionPhase not cleared before micro-task"
    )
    assert "currentStructuredAction = null" in between, (
        "currentStructuredAction not cleared before micro-task"
    )
    assert "_currentAnimationFile = null" in between, (
        "_currentAnimationFile not cleared before micro-task"
    )


def test_webui_cache_bypass_for_structured_descriptor() -> None:
    """When a descriptorOverride with intro/outro is provided but the cached action
    is a plain clip (no intro/outro), the code must bypass the cache to create the
    correct structured action."""
    content = VIEWER.read_text(encoding="utf-8")
    assert "descExpectsStructured" in content
    assert "cachedIsStructured" in content
    assert "useCached" in content
    assert "Bypassing stale simple-action cache" in content


def test_webui_structured_phase_preserved_for_non_authoritative_summary() -> None:
    """A non-authoritative backend summary with phase='clip' or phase='loop' must
    not stomp the real local structured phase while intro/outro are running."""
    content = VIEWER.read_text(encoding="utf-8")
    assert "incomingPhaseAuthoritative" in content
    assert "incomingPhase === 'loop' || incomingPhase === 'clip'" in content
    assert (
        "String(this.currentActionName).toLowerCase() === incomingActionName" in content
    )
    assert "!incomingPhaseAuthoritative" in content


def test_webui_resolves_descriptor_tuples_for_restore_and_resync() -> None:
    """The viewer must resolve descriptor ids during restore, pending replay,
    and resync instead of relying on backend file-path payloads."""
    content = VIEWER.read_text(encoding="utf-8")
    assert "const lastDescriptorId = (typeof last.descriptor === 'string')" in content
    assert "window.karadaResolveAnimationDescriptor(summary.descriptor)" in content
    assert (
        "const animationRef = resolved ? (resolved.animation_url || null) : null"
        in content
    )
    assert (
        "const descriptorData = resolved ? (resolved.descriptor_data || null) : null"
        in content
    )


def test_webui_crossfade_timeouts_are_generation_guarded() -> None:
    """Delayed cleanup from an old transition must not interfere with the next one."""
    content = VIEWER.read_text(encoding="utf-8")
    assert "this._transitionGeneration = 0" in content
    assert "this._baseIdleDropTimer = null" in content
    assert (
        "this._transitionGeneration = (this._transitionGeneration || 0) + 1" in content
    )
    assert "this._cancelBaseIdleFloorDrop();" in content
    assert "_scheduleBaseIdleFloorDrop" in content
    assert "if (this._transitionGeneration !== generation) return;" in content
    assert "action.__synthFadeStopTimer" in content
    assert "reclaimedByCurrentTransition" in content
    assert "action === this.currentAction" in content
    assert "action === this._baseIdleAction" in content


def test_webui_idle_fallback_filters_non_loopable_variants() -> None:
    """Base idle selection must not randomly choose play-once transition clips
    placed under the idle folder at runtime."""
    content = VIEWER.read_text(encoding="utf-8")
    assert "Excluding non-loopable IDLE variants from fallback queue" in content
    assert "const hasStructuredNoLoop" in content
    assert "const isPlayOnce = !!(descriptor && descriptor.play_once)" in content
    assert "isLoopable: !(isPlayOnce || hasStructuredNoLoop)" in content
    assert "!files.includes(this._idleQueue.currentFile)" in content
    assert "!files.includes(this._idleQueue.nextFile)" in content


def test_webui_summoning_bootstrap_uses_fresh_server_state() -> None:
    """Summoning must reset local bootstrap caches and rehydrate pose/expression
    from a fresh Karada snapshot instead of reusing browser globals."""
    content = VIEWER.read_text(encoding="utf-8")
    assert "_resetSummoningBootstrapCaches" in content
    assert "window.__synth_current_animation_state = null" in content
    assert "window.__synth_last_rich_animation_state = null" in content
    assert "fetch('/api/karada/state', { cache: 'no-store' })" in content
    assert "animationHandler.resetBootstrapState()" in content
    assert "_applyFreshSummoningFaceValues" in content


def test_webui_touch_dispatches_authoritative_server_state() -> None:
    """Touch interaction must no longer start a local-only animation; it must
    send an authoritative touch state to the server so all clients stay in sync."""
    content = VIEWER.read_text(encoding="utf-8")
    assert "const __synthTouchOverlayContextId = '__webui_touch_overlay'" in content
    assert "type: 'touch'" in content
    assert "fetch('/api/animation_state'" in content
    assert "state: 'touch'" in content
    assert "Dispatched authoritative touch state to server" in content
    assert "animationHandler.startAction('touch'" not in content


def test_webui_remote_face_updates_replace_previous_snapshot() -> None:
    """Server-driven avatar_face updates must replace the previous remote face
    snapshot so stale morphs do not stick around after upstream failures."""
    content = VIEWER.read_text(encoding="utf-8")
    assert "clearRemoteFaceValues()" in content
    assert "applyRemoteFaceValues(values)" in content
    assert "this._remoteFaceValueKeys = new Set()" in content
    assert "if (incomingKeys.has(key)) return;" in content
    assert "handler.applyRemoteFaceValues(values || {});" in content


def test_only_a_model_that_looks_down_minus_z_is_turned_to_face_the_camera() -> None:
    """A model facing -Z is turned by PI; one already facing +Z is not. Turning every model
    by PI left the VRM 1.0 skins (VRoid Studio 2.x) standing backwards."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "vrm.scene.rotation.y = facesMinusZ ? Math.PI : 0;" in text
    assert "vrm.scene.rotation.y = Math.PI;" not in text


def test_concurrent_loads_of_one_clip_share_a_single_load() -> None:
    """The animation cache fills only when a load ends, so calls made meanwhile each fetched and
    converted the same FBX (Idle.fbx ~40 times at startup). They wait for the load in flight."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "this._animationLoads = new Map()" in text
    assert "const inFlight = this._animationLoads.get(loadKey);" in text
    assert "async _loadAnimationUncached(" in text


def test_the_preload_wait_cancels_its_timeout_timer() -> None:
    """The timer of the 'timed out' warning was never cleared, so it fired 20 s after every wait
    even when the clip had been ready from the start."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "hardTimer = setTimeout(" in text
    assert "clearTimeout(hardTimer)" in text


def test_the_gaze_ahead_follows_the_way_the_model_looks() -> None:
    """A model looks down +Z or -Z in its own frame: a fixed -Z aimed the eyes behind a head facing +Z."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "currentVRM.__synthFacesMinusZ ?? (currentVRM.meta?.metaVersion === '0')" in text
    assert "__synthTmpForward.set(0, 0, aheadZ)" in text


def test_an_expression_source_starts_the_frame_loop_that_draws_it() -> None:
    """The loop started only at the end of applyAnimationState, which a server-driven session never calls:
    the lipsync and the [em_] tags were added as sources and never drawn."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "_ensureExpressionTicking() {" in text
    body = text[text.index("    addExpressionSource(source) {") :].split("\n    }\n", 1)[0]
    assert "this._ensureExpressionTicking();" in body
    assert text.count("const tick = (now) => {") == 1


def test_switching_idle_variants_does_not_drop_the_new_idle_to_the_floor() -> None:
    """_crossFadeCleanup lowers the base idle to the floor weight for an overlay taking over; when the
    new action IS the base idle (idle -> idle) nothing takes over, and the body stayed on the bind pose."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "baseIdle && newAction !== baseIdle && typeof baseIdle.setEffectiveWeight" in text


def test_a_reload_draws_the_resolved_face_not_the_raw_emotions() -> None:
    """The Karada state carries ``face_values`` (the emotions) and ``face`` (what to draw): drawing the
    emotions as weights put happy 0.55 + relaxed 0.35 + neutral 0.5 on the face, a wide open-mouthed grin."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "fullState && fullState.face && typeof fullState.face === 'object'" in text
    assert "? fullState.face\n" in text
    assert "fullState.face_values" not in text


def test_a_non_finite_gaze_value_never_reaches_the_look_at_target() -> None:
    """A NaN look-at position stays NaN through every lerp and draws the eyes as blank ovals."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "const __synthFiniteVec" in text
    heal = text.index("if (!__synthFiniteVec(__synthLookAtTarget.position))")
    assert heal < text.index("__synthLookAtTarget.position.lerp(desiredTarget")
    assert "if (!__synthFiniteVec(defaultTarget))" in text
    assert "if (!__synthFiniteVec(desiredTarget))" in text
    assert "Number.isFinite(ndcX)" in text or "isFinite(ndcX)" in text


def test_the_model_is_turned_by_the_way_it_looks_not_by_its_vrm_version() -> None:
    """A VRM 1.0 model is served facing -Z (Core: core/vrm_front.py), so the version no longer says
    which way a model looks: the left arm does (+X facing +Z, -X facing -Z)."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "const __synthFacesMinusZ = (vrm) =>" in text
    assert "getRawBoneNode('leftUpperArm')" in text and "getRawBoneNode('rightUpperArm')" in text
    assert "vrm.scene.rotation.y = facesMinusZ ? Math.PI : 0;" in text
    assert "vrm.scene.rotation.y = vrm.meta?.metaVersion === '0' ? Math.PI : 0;" not in text
    assert "currentVRM.__synthFacesMinusZ" in text


def test_mixamo_retarget_mirrors_by_measured_facing_not_by_version():
    """The X/Z mirror follows which way the normalized rig faces, so a VRM 1.0 turned by Karada is mirrored too."""
    text = (VIEWER.parent / "loadMixamoAnimation.js").read_text(encoding="utf-8")
    assert "vrm.__synthFacesMinusZ ?? ( vrm.meta?.metaVersion === '0' )" in text
    assert "vrm.meta?.metaVersion === '0' && i %" not in text


def test_the_look_at_front_follows_the_way_the_model_looks() -> None:
    """A VRM 1.0 turned to face -Z by Karada needs lookAt.faceFront at -Z, or the eyes get 180 degrees of yaw."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "if (facesMinusZ && vrm.lookAt && vrm.lookAt.faceFront) vrm.lookAt.faceFront.set(0, 0, -1);" in text


def test_overlapping_avatar_loads_keep_only_the_newest() -> None:
    """The skins page refreshes after an upload and again after the activation; a slow older load of a big
    model finished last and put the previous skin back on."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "const loadSeq = ++__synthVrmLoadSeq;" in text
    assert text.count("loadSeq !== __synthVrmLoadSeq") >= 4  # after the download, the parse, the animations, the error path
    assert "refreshSeq !== __synthRefreshSeq" in text
    # the guard sits before the scene is touched
    assert text.index("loadSeq !== __synthVrmLoadSeq") < text.index("scene.add(vrm.scene)")


def test_the_eye_fallback_reruns_after_load() -> None:
    """White/open eyes until reload mean the iris texture degraded AFTER load, so the fallback is a
    named function that runs at load, on a slow timer and when the tab becomes visible again."""
    text = VIEWER.read_text(encoding="utf-8")
    assert "function applyEyeMaterialFallback" in text
    assert "window.applyEyeMaterialFallback = applyEyeMaterialFallback" in text
    assert "applyEyeMaterialFallback(vrm, 'load')" in text
    assert "scheduleEyeFallbackRecheck()" in text
