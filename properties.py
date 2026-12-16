"""Scene-level and per-object PropertyGroups for BeatSync."""

import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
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


# ---------------------------------------------------------------------------
# Property Callbacks
# ---------------------------------------------------------------------------

def _on_smoothing_update(self, context: bpy.types.Context) -> None:
    """Re-apply live smoothing to baked audio F-Curves when the slider moves."""
    if context is None or getattr(context, "scene", None) is None:
        return
    from . import audio_engine

    audio_engine.apply_smoothing_to_controller(context.scene)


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


# ---------------------------------------------------------------------------
# PropertyGroups
# ---------------------------------------------------------------------------

class BeatSyncSceneSettings(bpy.types.PropertyGroup):
    """Scene-level audio analyzer settings, band frequency bounds, and target state."""

    audio_filepath: StringProperty(
        name="Audio Track",
        description="Audio file (.mp3, .wav, .ogg, .flac) to analyze and bake",
        default="",
        subtype="FILE_PATH",
    )

    sync_to_sequencer: BoolProperty(
        name="Sync to Timeline Audio",
        description="Load the audio track into the Video Sequencer at frame start and enable scrubbing",
        default=True,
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
