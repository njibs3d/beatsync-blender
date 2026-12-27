"""Multi-band audio analyzer, F-Curve baker, and scene reset operators for BeatSync."""

import json
import os

import bpy
from bpy.props import StringProperty

from . import compat, properties


def _raw_cache_key(band_id: str) -> str:
    """Return the internal custom property key storing raw normalized samples."""
    return f"_bs_raw_{band_id}"


def get_controller(scene: bpy.types.Scene | None = None) -> bpy.types.Object | None:
    """Return the ``BeatSync_Controller`` empty object if it exists."""
    if scene is not None and properties.CONTROLLER_NAME in scene.objects:
        return scene.objects[properties.CONTROLLER_NAME]
    return bpy.data.objects.get(properties.CONTROLLER_NAME)


def _get_or_create_beatsync_collection(scene: bpy.types.Scene) -> bpy.types.Collection:
    """Ensure the dedicated ``BeatSync`` collection exists and is linked to ``scene``."""
    col = bpy.data.collections.get(properties.COLLECTION_NAME)
    if col is None:
        col = bpy.data.collections.new(properties.COLLECTION_NAME)

    if col.name not in scene.collection.children:
        scene.collection.children.link(col)

    return col


def get_or_create_controller(context: bpy.types.Context) -> bpy.types.Object:
    """Create or reuse ``BeatSync_Controller`` tucked cleanly in the ``BeatSync`` collection.

    Initializes all four normalized audio band float properties (``0.0 - 1.0``)
    and hides the empty from viewport clutter and rendering while keeping it
    active in the dependency graph for live driver evaluation.
    """
    scene = context.scene
    col = _get_or_create_beatsync_collection(scene)

    ctrl = bpy.data.objects.get(properties.CONTROLLER_NAME)
    if ctrl is None:
        ctrl = bpy.data.objects.new(properties.CONTROLLER_NAME, None)
        ctrl.empty_display_type = "PLAIN_AXES"
        ctrl.empty_display_size = 0.2

    if ctrl.name not in col.objects:
        col.objects.link(ctrl)

    # Unlink from master scene collection if previously placed there
    if ctrl.name in scene.collection.objects:
        scene.collection.objects.unlink(ctrl)

    # Keep controller invisible, unselectable, and non-renderable while active in depsgraph
    ctrl.hide_render = True
    ctrl.hide_select = True
    ctrl.hide_viewport = False
    try:
        ctrl.hide_set(True)
    except RuntimeError:
        pass

    # Lock transforms so the helper empty stays pinned at world origin
    ctrl.lock_location = (True, True, True)
    ctrl.lock_rotation = (True, True, True)
    ctrl.lock_scale = (True, True, True)

    for band_id, _label, _low, _high, desc in properties.BAND_DEFINITIONS:
        current = float(ctrl.get(band_id, 0.0))
        compat.set_custom_float_prop(
            ctrl,
            band_id,
            current,
            min_val=0.0,
            max_val=1.0,
            soft_min=0.0,
            soft_max=1.0,
            default=0.0,
            subtype="FACTOR",
            description=desc,
        )

    return ctrl


def _store_raw_band_samples(
    ctrl: bpy.types.Object,
    band_id: str,
    points: list[tuple[float, float]],
) -> None:
    """Persist normalized raw curve samples on the controller for reversible live smoothing."""
    compact = [[round(x, 4), round(y, 6)] for x, y in points]
    ctrl[_raw_cache_key(band_id)] = json.dumps(compact, separators=(",", ":"))


def _load_raw_band_samples(
    ctrl: bpy.types.Object,
    band_id: str,
) -> list[tuple[float, float]] | None:
    """Load cached raw normalized samples for ``band_id`` if present."""
    raw = ctrl.get(_raw_cache_key(band_id))
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = json.loads(raw)
        return [(float(pair[0]), float(pair[1])) for pair in parsed]
    except (ValueError, TypeError, IndexError):
        return None


def apply_smoothing_to_controller(scene: bpy.types.Scene) -> None:
    """Apply ``scene.beatsync.smoothing`` across all four baked audio band F-Curves."""
    ctrl = get_controller(scene)
    if ctrl is None or ctrl.animation_data is None:
        return

    fcurves = compat.get_action_fcurves(ctrl.animation_data)
    if fcurves is None:
        return

    smoothing = float(scene.beatsync.smoothing)
    for band_id in properties.BAND_IDS:
        data_path = f'["{band_id}"]'
        fc = compat.find_fcurve(fcurves, data_path)
        if fc is None:
            continue
        raw_points = _load_raw_band_samples(ctrl, band_id)
        compat.apply_fcurve_smoothing(fc, raw_points, smoothing)

    ctrl.update_tag()
    try:
        scene.frame_set(scene.frame_current)
    except RuntimeError:
        pass


def _get_band_hz_range(bs: properties.BeatSyncSceneSettings, band_id: str) -> tuple[float, float]:
    """Read and sanitize the configured ``(low_hz, high_hz)`` range for ``band_id``."""
    low = float(getattr(bs, f"{band_id}_low"))
    high = float(getattr(bs, f"{band_id}_high"))
    low = max(1.0, min(low, 22000.0))
    high = max(low + 1.0, min(high, 22050.0))
    return low, high


def setup_sequencer_from_settings(scene: bpy.types.Scene, filepath: str):
    """Validate ``filepath`` and automatically configure it in the Video Sequencer."""
    abs_path = bpy.path.abspath(filepath)
    if not abs_path or not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Audio file not found: {abs_path or filepath}")

    ext = os.path.splitext(abs_path)[1].lower()
    if ext not in properties.SUPPORTED_AUDIO_EXTENSIONS:
        supported = ", ".join(sorted(properties.SUPPORTED_AUDIO_EXTENSIONS))
        raise ValueError(f"Unsupported audio format '{ext}'. Supported: {supported}")

    bs = scene.beatsync
    start_frame = int(bs.sequencer_start_frame) if bs.sequencer_use_custom_start else int(scene.frame_start)
    return compat.sync_audio_to_sequencer(
        scene,
        abs_path,
        frame_start=start_frame,
        channel=int(bs.sequencer_channel),
        volume=float(bs.sequencer_volume),
        show_waveform=bool(bs.sequencer_show_waveform),
        use_memory_cache=bool(bs.sequencer_use_cache),
        match_frame_range=bool(bs.match_frame_range),
        configure_render_audio=bool(bs.sequencer_configure_render_audio),
    )


def _set_audio_filepath_silently(bs, raw_path: str) -> None:
    """Update ``bs.audio_filepath`` without re-triggering the auto-setup update hook."""
    if bs.audio_filepath == raw_path:
        return
    prev = properties._SUPPRESS_AUTO_SEQ_SYNC
    properties._SUPPRESS_AUTO_SEQ_SYNC = True
    try:
        bs.audio_filepath = raw_path
    finally:
        properties._SUPPRESS_AUTO_SEQ_SYNC = prev


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

class BEATSYNC_OT_setup_sequencer_audio(bpy.types.Operator):
    """Automatically load and configure the audio track in the Video Sequencer"""

    bl_idname = "beatsync.setup_sequencer_audio"
    bl_label = "Auto-Setup Audio in Sequencer"
    bl_description = (
        "Create the Video Sequencer if needed, place the audio strip with waveform & RAM cache, "
        "unmute audio, enable scrubbing + AV-Sync, and optionally match timeline duration"
    )
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(
        name="Audio File",
        description="Path to an .mp3, .wav, .ogg, or .flac audio file",
        default="",
        subtype="FILE_PATH",
    )

    filter_glob: StringProperty(
        default="*.mp3;*.wav;*.ogg;*.flac",
        options={"HIDDEN"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return context is not None and context.scene is not None

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event):
        bs = context.scene.beatsync
        candidate = self.filepath or bs.audio_filepath
        if not candidate:
            context.window_manager.fileselect_add(self)
            return {"RUNNING_MODAL"}
        self.filepath = candidate
        return self.execute(context)

    def execute(self, context: bpy.types.Context):
        scene = context.scene
        bs = scene.beatsync

        raw_path = self.filepath.strip() or bs.audio_filepath.strip()
        if not raw_path:
            self.report({"ERROR"}, "Please select an audio file (.mp3, .wav, .ogg, .flac) first.")
            return {"CANCELLED"}

        _set_audio_filepath_silently(bs, raw_path)

        try:
            strip = setup_sequencer_from_settings(scene, raw_path)
        except Exception as exc:
            self.report({"ERROR"}, f"Sequencer audio setup failed: {exc}")
            return {"CANCELLED"}

        ch = getattr(strip, "channel", 1)
        f_start = int(getattr(strip, "frame_start", scene.frame_start))
        f_end_raw = getattr(strip, "frame_final_end", None)
        if f_end_raw is not None:
            f_end = max(f_start, int(round(f_end_raw)) - 1)
            msg = (
                f"Sequencer ready: '{os.path.basename(bpy.path.abspath(raw_path))}' "
                f"on Ch {ch} (Frames {f_start}-{f_end})."
            )
        else:
            msg = f"Sequencer ready: '{os.path.basename(bpy.path.abspath(raw_path))}' on Ch {ch}."

        self.report({"INFO"}, msg)
        return {"FINISHED"}


class BEATSYNC_OT_match_frame_range(bpy.types.Operator):
    """Match the scene's End Frame to the synced BeatSync_Audio strip duration"""

    bl_idname = "beatsync.match_frame_range"
    bl_label = "Match Timeline to Audio"
    bl_description = "Set the scene End Frame to match the full length of the BeatSync_Audio strip"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        return compat.find_beatsync_audio_strip(context.scene) is not None

    def execute(self, context: bpy.types.Context):
        scene = context.scene
        strip = compat.find_beatsync_audio_strip(scene)
        if strip is None:
            self.report({"WARNING"}, "No BeatSync_Audio strip found in the Video Sequencer.")
            return {"CANCELLED"}

        final_end = getattr(strip, "frame_final_end", None)
        if final_end is None:
            self.report({"WARNING"}, "Could not determine audio strip end frame.")
            return {"CANCELLED"}

        end_frame = max(int(scene.frame_start), int(round(final_end)) - 1)
        scene.frame_end = end_frame
        self.report({"INFO"}, f"Scene End Frame matched to audio ({scene.frame_start}-{end_frame}).")
        return {"FINISHED"}


class BEATSYNC_OT_remove_sequencer_audio(bpy.types.Operator):
    """Remove the BeatSync_Audio strip from the Video Sequencer"""

    bl_idname = "beatsync.remove_sequencer_audio"
    bl_label = "Remove Sequencer Audio"
    bl_description = "Remove the BeatSync_Audio strip from the Video Sequencer without deleting baked F-Curves"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        return compat.find_beatsync_audio_strip(context.scene) is not None

    def execute(self, context: bpy.types.Context):
        removed = compat.remove_beatsync_audio_strip(context.scene)
        if removed == 0:
            self.report({"WARNING"}, "No BeatSync_Audio strip found to remove.")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Removed {removed} BeatSync audio strip(s) from the Video Sequencer.")
        return {"FINISHED"}


class BEATSYNC_OT_analyze_audio(bpy.types.Operator):
    """Analyze an audio track into 4 normalized 0.0-1.0 frequency-band F-Curves"""

    bl_idname = "beatsync.analyze_audio"
    bl_label = "Analyze & Bake Beats"
    bl_description = (
        "Bake Sub-Bass, Kick, Mids, and Highs frequency bands into normalized "
        "0.0-1.0 F-Curves and optionally sync audio to the Video Sequencer"
    )
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(
        name="Audio File",
        description="Path to an .mp3, .wav, .ogg, or .flac audio file",
        default="",
        subtype="FILE_PATH",
    )

    filter_glob: StringProperty(
        default="*.mp3;*.wav;*.ogg;*.flac",
        options={"HIDDEN"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        return context is not None and context.scene is not None

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event):
        bs = context.scene.beatsync
        candidate = self.filepath or bs.audio_filepath
        if not candidate:
            context.window_manager.fileselect_add(self)
            return {"RUNNING_MODAL"}
        self.filepath = candidate
        return self.execute(context)

    def execute(self, context: bpy.types.Context):
        scene = context.scene
        bs = scene.beatsync

        raw_path = self.filepath.strip() or bs.audio_filepath.strip()
        if not raw_path:
            self.report({"ERROR"}, "Please select an audio file (.mp3, .wav, .ogg, .flac) first.")
            return {"CANCELLED"}

        abs_path = bpy.path.abspath(raw_path)
        if not os.path.isfile(abs_path):
            self.report({"ERROR"}, f"Audio file not found: {abs_path}")
            return {"CANCELLED"}

        ext = os.path.splitext(abs_path)[1].lower()
        if ext not in properties.SUPPORTED_AUDIO_EXTENSIONS:
            supported = ", ".join(sorted(properties.SUPPORTED_AUDIO_EXTENSIONS))
            self.report({"ERROR"}, f"Unsupported audio format '{ext}'. Supported: {supported}")
            return {"CANCELLED"}

        # Keep scene property in sync without triggering duplicate VSE setup
        _set_audio_filepath_silently(bs, raw_path)

        ctrl = get_or_create_controller(context)
        attack = float(bs.attack)
        release = float(bs.release)
        smoothing = float(bs.smoothing)

        baked_bands = 0
        silent_bands: list[str] = []

        for band_id, label, _def_low, _def_high, _desc in properties.BAND_DEFINITIONS:
            low_hz, high_hz = _get_band_hz_range(bs, band_id)
            data_path = f'["{band_id}"]'

            try:
                fcurve = compat.bake_sound_to_fcurve(
                    context=context,
                    controller_obj=ctrl,
                    data_path=data_path,
                    filepath=abs_path,
                    low_hz=low_hz,
                    high_hz=high_hz,
                    attack=attack,
                    release=release,
                    collection_name=properties.COLLECTION_NAME,
                )
            except Exception as exc:
                self.report({"ERROR"}, f"Failed baking {label} ({low_hz:.0f}-{high_hz:.0f} Hz): {exc}")
                return {"CANCELLED"}

            if fcurve is None:
                self.report({"ERROR"}, f"No F-Curve produced for band '{label}'.")
                return {"CANCELLED"}

            peak_val, normalized_points = compat.normalize_fcurve(fcurve)
            _store_raw_band_samples(ctrl, band_id, normalized_points)
            compat.apply_fcurve_smoothing(fcurve, normalized_points, smoothing)

            if peak_val <= 1e-8:
                silent_bands.append(label)
            baked_bands += 1

        # Optional automatic Video Sequencer setup (strip, waveform, cache, scrubbing, frame_end)
        if bs.sync_to_sequencer:
            try:
                setup_sequencer_from_settings(scene, abs_path)
            except Exception as exc:
                self.report({"WARNING"}, f"Bands baked, but VSE sync failed: {exc}")

        bs.is_baked = True
        bs.last_baked_file = os.path.basename(abs_path)

        # Force immediate evaluation so Live Band Monitor reflects current frame
        ctrl.update_tag()
        scene.frame_set(scene.frame_current)

        summary = f"BeatSync baked {baked_bands} normalized bands from '{bs.last_baked_file}'."
        if silent_bands:
            summary += f" (Silent bands: {', '.join(silent_bands)})"
        self.report({"INFO"}, summary)
        return {"FINISHED"}


class BEATSYNC_OT_reset_all(bpy.types.Operator):
    """Remove all BeatSync drivers, controller data, and synced audio strips"""

    bl_idname = "beatsync.reset_all"
    bl_label = "Reset / Clear All BeatSync"
    bl_description = (
        "Unlink all BeatSync-driven objects, restore their pre-link values, "
        "remove BeatSync_Controller, and clear the synced VSE audio strip"
    )
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        scene = context.scene
        if (
            scene.beatsync.is_baked
            or len(scene.beatsync.custom_links) > 0
            or get_controller(scene) is not None
        ):
            return True
        from . import reactor_engine

        if any(reactor_engine.is_object_linked(obj) for obj in scene.objects):
            return True
        if compat.find_beatsync_audio_strip(scene) is not None:
            return True
        return False

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context: bpy.types.Context):
        from . import reactor_engine

        scene = context.scene
        unlinked_count = 0

        # Unlink all universal property links first (restores baselines across all datablocks)
        unlinked_universal = reactor_engine.unlink_all_universal_links(scene)

        for obj in list(bpy.data.objects):
            if obj.name == properties.CONTROLLER_NAME:
                continue
            if reactor_engine.is_object_linked(obj):
                reactor_engine.unlink_single_object(obj)
                unlinked_count += 1

        # Remove synced audio strip
        compat.remove_beatsync_audio_strip(scene)

        # Remove controller object and its action if exclusively used
        ctrl = bpy.data.objects.get(properties.CONTROLLER_NAME)
        if ctrl is not None:
            action = ctrl.animation_data.action if ctrl.animation_data else None
            bpy.data.objects.remove(ctrl, do_unlink=True)
            if action is not None and action.users == 0:
                bpy.data.actions.remove(action, do_unlink=True)

        # Remove dedicated BeatSync collection if empty
        col = bpy.data.collections.get(properties.COLLECTION_NAME)
        if col is not None and len(col.objects) == 0 and len(col.children) == 0:
            bpy.data.collections.remove(col, do_unlink=True)

        scene.beatsync.is_baked = False
        scene.beatsync.last_baked_file = ""

        scene.frame_set(scene.frame_current)
        self.report(
            {"INFO"},
            (
                f"BeatSync reset complete "
                f"({unlinked_count} object(s), {unlinked_universal} universal link(s) restored)."
            ),
        )
        return {"FINISHED"}


CLASSES = (
    BEATSYNC_OT_setup_sequencer_audio,
    BEATSYNC_OT_match_frame_range,
    BEATSYNC_OT_remove_sequencer_audio,
    BEATSYNC_OT_analyze_audio,
    BEATSYNC_OT_reset_all,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister() -> None:
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
