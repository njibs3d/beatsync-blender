"""Scene-level and per-object PropertyGroups for BeatSync."""

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)


CONTROLLER_NAME = "BeatSync_Controller"
COLLECTION_NAME = "BeatSync"
SUPPORTED_AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".flac"}

# (prop_id, short_label, default_low_hz, default_high_hz, description)
BAND_DEFINITIONS: tuple[tuple[str, str, float, float, str], ...] = (
    ("sub_bass", "Sub-Bass", 20.0, 120.0, "Sub-Bass low end (20 - 120 Hz)"),
    ("punch_kick", "Kick", 120.0, 250.0, "Kick drum punch (120 - 250 Hz)"),
    ("mids_vocal", "Mids", 250.0, 2500.0, "Mids, snares & vocals (250 - 2500 Hz)"),
    ("highs_hats", "Highs", 4000.0, 16000.0, "Hi-hats, cymbals & shimmer (4000 - 16000 Hz)"),
)

BAND_IDS: tuple[str, ...] = tuple(b[0] for b in BAND_DEFINITIONS)
BAND_INDEX_MAP: dict[str, int] = {band_id: idx for idx, band_id in enumerate(BAND_IDS)}

BAND_ENUM_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("sub_bass", "Sub-Bass", "20 - 120 Hz deep bass drops and sub energy"),
    ("punch_kick", "Kick", "120 - 250 Hz punchy kick transient"),
    ("mids_vocal", "Mids", "250 - 2500 Hz vocals, synths, and snares"),
    ("highs_hats", "Highs", "4000 - 16000 Hz hi-hats, air, and shimmer"),
)

AXIS_ENUM_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("ALL", "All", "Drive all X, Y, and Z axes uniformly"),
    ("X", "X", "Drive only the X axis"),
    ("Y", "Y", "Drive only the Y axis"),
    ("Z", "Z", "Drive only the Z axis"),
)

CUSTOM_TARGET_SCOPE_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("OBJECT", "Object", "Active object (modifiers, geometry nodes, constraints, transforms, custom props)"),
    ("OBJECT_DATA", "Object Data", "Active object's data block (Camera, Light, Curve, Text, Mesh)"),
    ("MATERIAL", "Active Material", "Active material's Shader Node Tree"),
    ("SHAPE_KEYS", "Shape Keys", "Active object's Shape Keys datablock"),
    ("WORLD", "World Shader", "Active Scene World's Shader Node Tree"),
    ("COMPOSITOR", "Compositor", "Active Scene Compositor Node Tree"),
    ("SCENE", "Scene", "Active Scene datablock"),
)


# ---------------------------------------------------------------------------
# Property Callbacks
# ---------------------------------------------------------------------------

_SUPPRESS_AUTO_SEQ_SYNC = False


def _on_smoothing_update(self, context: bpy.types.Context) -> None:
    """Re-apply live smoothing to baked audio F-Curves when the slider moves."""
    if context is None or getattr(context, "scene", None) is None:
        return
    from . import audio_engine

    audio_engine.apply_smoothing_to_controller(context.scene)


def _on_audio_filepath_update(self, context: bpy.types.Context) -> None:
    """Automatically set up the chosen audio track in the Video Sequencer when enabled."""
    if _SUPPRESS_AUTO_SEQ_SYNC:
        return
    if context is None or getattr(context, "scene", None) is None:
        return
    if not getattr(self, "sync_to_sequencer", False):
        return
    raw_path = getattr(self, "audio_filepath", "").strip()
    if not raw_path:
        return
    from . import audio_engine

    try:
        audio_engine.setup_sequencer_from_settings(context.scene, raw_path)
    except (FileNotFoundError, ValueError, RuntimeError):
        pass


def _on_sequencer_strip_update(self, context: bpy.types.Context) -> None:
    """Sync live Sequencer volume, waveform, and RAM cache toggles to BeatSync_Audio strip."""
    if context is None or getattr(context, "scene", None) is None:
        return
    from . import compat

    strip = compat.find_beatsync_audio_strip(context.scene)
    if strip is None:
        return
    if hasattr(strip, "volume"):
        strip.volume = max(0.0, float(self.sequencer_volume))
    if hasattr(strip, "show_waveform"):
        strip.show_waveform = bool(self.sequencer_show_waveform)
    sound_data = getattr(strip, "sound", None)
    if sound_data is not None and hasattr(sound_data, "use_memory_cache"):
        sound_data.use_memory_cache = bool(self.sequencer_use_cache)


def _tag_object_dependents(obj: bpy.types.Object) -> None:
    """Force instant depsgraph refresh for an object, its data, and active material."""
    obj.update_tag()
    data = getattr(obj, "data", None)
    if data is not None:
        data.update_tag()
    mat = getattr(obj, "active_material", None)
    if mat is not None:
        mat.update_tag()
        node_tree = getattr(mat, "node_tree", None)
        if node_tree is not None:
            node_tree.update_tag()


def _make_obj_float_getter(prop_name: str, default_val: float):
    def _getter(self) -> float:
        obj = getattr(self, "id_data", None)
        if obj is None:
            return default_val
        return float(obj.get(prop_name, default_val))

    return _getter


def _make_obj_float_setter(prop_name: str):
    def _setter(self, value: float) -> None:
        obj = getattr(self, "id_data", None)
        if obj is None:
            return
        obj[prop_name] = float(value)
        _tag_object_dependents(obj)

    return _setter


def _get_obj_target_band(self) -> int:
    obj = getattr(self, "id_data", None)
    if obj is None:
        return 0
    band_id = str(obj.get("bs_band", "sub_bass"))
    return BAND_INDEX_MAP.get(band_id, 0)


def _set_obj_target_band(self, value: int) -> None:
    obj = getattr(self, "id_data", None)
    if obj is None:
        return
    if 0 <= value < len(BAND_IDS):
        new_band = BAND_IDS[value]
    else:
        new_band = "sub_bass"

    from . import audio_engine, reactor_engine

    obj["bs_band"] = new_band
    ctrl = audio_engine.get_controller()
    if ctrl is not None:
        reactor_engine.update_object_driver_band(obj, new_band, ctrl)
    _tag_object_dependents(obj)


def _on_link_item_update(self, context: bpy.types.Context) -> None:
    """Sync live tuning edits on a BeatSyncLinkItem to its driver immediately."""
    if context is None or getattr(context, "scene", None) is None:
        return
    if not getattr(self, "link_id", ""):
        return
    from . import reactor_engine

    reactor_engine.sync_universal_link_item(context.scene, self)


# ---------------------------------------------------------------------------
# PropertyGroups
# ---------------------------------------------------------------------------

class BeatSyncLinkItem(bpy.types.PropertyGroup):
    """Stores metadata and live-tunable driver controls for any universal BeatSync property link."""

    link_id: StringProperty(
        name="Link ID",
        description="Stable internal prefix for controller tuning properties",
        default="",
    )

    label: StringProperty(
        name="Property Label",
        description="Human-readable label for the linked property",
        default="",
    )

    id_type: StringProperty(
        name="ID Type",
        default="OBJECT",
    )

    id_name: StringProperty(
        name="ID Name",
        default="",
    )

    parent_type: StringProperty(
        name="Parent ID Type",
        default="",
    )

    parent_name: StringProperty(
        name="Parent ID Name",
        default="",
    )

    data_path: StringProperty(
        name="Data Path",
        description="RNA data path relative to the target datablock",
        default="",
    )

    array_index: IntProperty(
        name="Array Index",
        description="Array component index (-1 for scalar properties)",
        default=-1,
    )

    band: EnumProperty(
        name="Band",
        description="Driving audio frequency band for this linked property",
        items=BAND_ENUM_ITEMS,
        default="sub_bass",
        update=_on_link_item_update,
    )

    base_value: FloatProperty(
        name="Base Value",
        description="Pre-link baseline value (editable live and restored on unlink)",
        default=0.0,
        precision=4,
        update=_on_link_item_update,
    )

    threshold: FloatProperty(
        name="Threshold (Gate)",
        description="Minimum normalized audio level (0.0 - 1.0) required to trigger reaction",
        default=0.25,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
        update=_on_link_item_update,
    )

    sensitivity: FloatProperty(
        name="Sensitivity",
        description="Multiplier controlling reaction intensity above the gate threshold",
        default=1.0,
        min=-100000.0,
        max=100000.0,
        soft_min=-20.0,
        soft_max=20.0,
        precision=3,
        update=_on_link_item_update,
    )

    min_val: FloatProperty(
        name="Min",
        description="Minimum clamped delta applied to the base value",
        default=0.0,
        min=-100000.0,
        max=100000.0,
        soft_min=-10.0,
        soft_max=10.0,
        precision=3,
        update=_on_link_item_update,
    )

    max_val: FloatProperty(
        name="Max Boost",
        description="Maximum clamped delta applied to the base value",
        default=1.0,
        min=-100000.0,
        max=100000.0,
        soft_min=0.0,
        soft_max=25.0,
        precision=3,
        update=_on_link_item_update,
    )

    invert: BoolProperty(
        name="Invert",
        description="Subtract the beat reaction from the base value instead of adding it",
        default=False,
        update=_on_link_item_update,
    )


class BeatSyncSceneSettings(bpy.types.PropertyGroup):
    """Scene-level audio analyzer settings, band frequency bounds, and target state."""

    audio_filepath: StringProperty(
        name="Audio Track",
        description="Audio file (.mp3, .wav, .ogg, .flac) to analyze and auto-setup in the Video Sequencer",
        default="",
        subtype="FILE_PATH",
        update=_on_audio_filepath_update,
    )

    sync_to_sequencer: BoolProperty(
        name="Auto-Setup in Sequencer",
        description=(
            "Automatically load the selected audio track into the Video Sequencer, "
            "display waveform, unmute audio, enable scrubbing, and AV-sync playback"
        ),
        default=True,
        update=_on_audio_filepath_update,
    )

    match_frame_range: BoolProperty(
        name="Match Timeline Length",
        description="Automatically set the scene's End Frame to match the full audio track duration",
        default=True,
    )

    sequencer_volume: FloatProperty(
        name="Volume",
        description="Live playback volume of the BeatSync_Audio strip in the Video Sequencer",
        default=1.0,
        min=0.0,
        max=2.0,
        soft_min=0.0,
        soft_max=1.5,
        subtype="FACTOR",
        update=_on_sequencer_strip_update,
    )

    sequencer_show_waveform: BoolProperty(
        name="Show Waveform",
        description="Display the audio waveform on the BeatSync_Audio strip in the Video Sequencer",
        default=True,
        update=_on_sequencer_strip_update,
    )

    sequencer_use_cache: BoolProperty(
        name="Cache Audio in RAM",
        description="Cache decoded audio in memory for responsive viewport scrubbing",
        default=True,
        update=_on_sequencer_strip_update,
    )

    sequencer_channel: IntProperty(
        name="Channel",
        description="Target VSE channel (0 automatically chooses the first empty channel)",
        default=0,
        min=0,
        max=128,
    )

    sequencer_use_custom_start: BoolProperty(
        name="Custom Start Frame",
        description="Place the audio strip at a custom start frame instead of the scene Start Frame",
        default=False,
    )

    sequencer_start_frame: IntProperty(
        name="Start Frame",
        description="Custom starting frame for the BeatSync_Audio strip in the Video Sequencer",
        default=1,
        min=0,
    )

    sequencer_configure_render_audio: BoolProperty(
        name="Auto-Enable Render Audio (AAC)",
        description="Automatically set FFmpeg audio codec to AAC when rendering video with Audio Codec set to None",
        default=True,
    )

    show_sequencer_options: BoolProperty(
        name="Sequencer Setup Options",
        description="Show Video Sequencer channel, start frame, waveform, cache, and render audio options",
        default=False,
    )

    smoothing: FloatProperty(
        name="Smoothing",
        description="Live non-destructive smoothing applied to all baked frequency curves",
        default=0.15,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
        update=_on_smoothing_update,
    )

    attack: FloatProperty(
        name="Attack",
        description="Envelope attack time (seconds) used during audio baking",
        default=0.005,
        min=0.001,
        max=0.5,
        precision=3,
    )

    release: FloatProperty(
        name="Release",
        description="Envelope release time (seconds) used during audio baking",
        default=0.18,
        min=0.01,
        max=2.0,
        precision=3,
    )

    show_band_ranges: BoolProperty(
        name="Band Ranges & Envelope",
        description="Show customizable Hz ranges and envelope attack/release settings",
        default=False,
    )

    # Band 1: Sub-Bass (20 - 120 Hz)
    sub_bass_low: FloatProperty(
        name="Sub-Bass Low (Hz)",
        description="Lowest frequency for the Sub-Bass band",
        default=20.0,
        min=1.0,
        max=20000.0,
        precision=0,
    )
    sub_bass_high: FloatProperty(
        name="Sub-Bass High (Hz)",
        description="Highest frequency for the Sub-Bass band",
        default=120.0,
        min=2.0,
        max=22050.0,
        precision=0,
    )

    # Band 2: Punch Kick (120 - 250 Hz)
    punch_kick_low: FloatProperty(
        name="Kick Low (Hz)",
        description="Lowest frequency for the Kick band",
        default=120.0,
        min=1.0,
        max=20000.0,
        precision=0,
    )
    punch_kick_high: FloatProperty(
        name="Kick High (Hz)",
        description="Highest frequency for the Kick band",
        default=250.0,
        min=2.0,
        max=22050.0,
        precision=0,
    )

    # Band 3: Mids / Vocal (250 - 2500 Hz)
    mids_vocal_low: FloatProperty(
        name="Mids Low (Hz)",
        description="Lowest frequency for the Mids/Vocal band",
        default=250.0,
        min=1.0,
        max=20000.0,
        precision=0,
    )
    mids_vocal_high: FloatProperty(
        name="Mids High (Hz)",
        description="Highest frequency for the Mids/Vocal band",
        default=2500.0,
        min=2.0,
        max=22050.0,
        precision=0,
    )

    # Band 4: Highs / Hi-Hats (4000 - 16000 Hz)
    highs_hats_low: FloatProperty(
        name="Highs Low (Hz)",
        description="Lowest frequency for the Highs/Hi-Hats band",
        default=4000.0,
        min=1.0,
        max=20000.0,
        precision=0,
    )
    highs_hats_high: FloatProperty(
        name="Highs High (Hz)",
        description="Highest frequency for the Highs/Hi-Hats band",
        default=16000.0,
        min=2.0,
        max=22050.0,
        precision=0,
    )

    # Active Reactor Linker controls
    active_band: EnumProperty(
        name="Target Band",
        description="Audio frequency band used when creating new reactor links",
        items=BAND_ENUM_ITEMS,
        default="sub_bass",
    )

    active_axis: EnumProperty(
        name="Target Axis",
        description="Transform axis affected by Scale, Location, or Rotation reactor links",
        items=AXIS_ENUM_ITEMS,
        default="ALL",
    )

    # Universal Property Linker controls
    show_custom_path_box: BoolProperty(
        name="Link by Data Path",
        description="Paste any Blender RNA data path to drive it with the beat",
        default=False,
    )

    custom_target_scope: EnumProperty(
        name="Target",
        description="Datablock scope for linking a custom RNA data path",
        items=CUSTOM_TARGET_SCOPE_ITEMS,
        default="OBJECT",
    )

    custom_data_path: StringProperty(
        name="Data Path",
        description=(
            "Any numeric RNA path (tip: right-click any slider in Blender -> Copy Data Path, "
            "or right-click -> Link to BeatSync directly)"
        ),
        default="",
    )

    custom_array_index: IntProperty(
        name="Index",
        description="Component index for vector/color properties (-1 drives all components)",
        default=-1,
        min=-1,
        max=16,
    )

    custom_links: CollectionProperty(type=BeatSyncLinkItem)
    active_link_index: IntProperty(name="Active Universal Link", default=0, min=0)
    next_link_seq: IntProperty(name="Next Link ID Sequence", default=1, min=1)

    # Read-only status metadata
    is_baked: BoolProperty(
        name="Audio Baked",
        description="Whether audio bands have been analyzed and baked for this scene",
        default=False,
    )

    last_baked_file: StringProperty(
        name="Last Baked File",
        description="Basename of the most recently analyzed audio track",
        default="",
    )


class BeatSyncObjectSettings(bpy.types.PropertyGroup):
    """Per-object live reactor tuning interface backed directly by ``bs_*`` custom properties."""

    target_band: EnumProperty(
        name="Band",
        description="Switch the driving frequency band for all BeatSync drivers on this object",
        items=BAND_ENUM_ITEMS,
        get=_get_obj_target_band,
        set=_set_obj_target_band,
    )

    threshold: FloatProperty(
        name="Threshold (Gate)",
        description="Minimum normalized audio level (0.0 - 1.0) required to trigger a reaction",
        min=0.0,
        max=1.0,
        soft_min=0.0,
        soft_max=1.0,
        subtype="FACTOR",
        get=_make_obj_float_getter("bs_threshold", 0.25),
        set=_make_obj_float_setter("bs_threshold"),
    )

    sensitivity: FloatProperty(
        name="Sensitivity",
        description="Multiplier controlling reaction strength above the gate threshold",
        min=-10000.0,
        max=100000.0,
        soft_min=0.0,
        soft_max=20.0,
        precision=3,
        get=_make_obj_float_getter("bs_sensitivity", 1.0),
        set=_make_obj_float_setter("bs_sensitivity"),
    )

    min_val: FloatProperty(
        name="Min Floor",
        description="Minimum clamped delta added to the object's base value",
        min=-100000.0,
        max=100000.0,
        soft_min=-5.0,
        soft_max=5.0,
        precision=3,
        get=_make_obj_float_getter("bs_min", 0.0),
        set=_make_obj_float_setter("bs_min"),
    )

    max_val: FloatProperty(
        name="Max Boost",
        description="Maximum clamped delta added to the object's base value",
        min=-100000.0,
        max=100000.0,
        soft_min=0.0,
        soft_max=25.0,
        precision=3,
        get=_make_obj_float_getter("bs_max", 1.0),
        set=_make_obj_float_setter("bs_max"),
    )


CLASSES = (
    BeatSyncLinkItem,
    BeatSyncSceneSettings,
    BeatSyncObjectSettings,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.beatsync = PointerProperty(type=BeatSyncSceneSettings)
    bpy.types.Object.beatsync = PointerProperty(type=BeatSyncObjectSettings)


def unregister() -> None:
    if hasattr(bpy.types.Object, "beatsync"):
        del bpy.types.Object.beatsync
    if hasattr(bpy.types.Scene, "beatsync"):
        del bpy.types.Scene.beatsync
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
