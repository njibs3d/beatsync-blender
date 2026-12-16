"""Centralized Blender 4.2 - 5.0+ compatibility utilities for BeatSync.

Handles API differences across Blender 4.2 LTS, 4.3, 4.4/4.5 Slotted Actions,
and Blender 5.0+ (removal of ``action.fcurves`` and ``sequence_editor.sequences``),
as well as safe Graph Editor context overrides for ``sound_to_samples``,
peak F-Curve normalization, live smoothing, and VSE audio sync.
"""

import math
import os
from typing import Any, Iterable

import bpy


AUDIO_STRIP_NAME = "BeatSync_Audio"
SMOOTH_MODIFIER_NAME = "BeatSync_Smooth"


# ---------------------------------------------------------------------------
# Custom Property UI Helpers
# ---------------------------------------------------------------------------

def set_custom_float_prop(
    id_block: bpy.types.ID,
    name: str,
    value: float,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    soft_min: float | None = None,
    soft_max: float | None = None,
    default: float | None = None,
    subtype: str = "NONE",
    description: str = "",
) -> None:
    """Create or update a float custom property and its UI metadata safely."""
    id_block[name] = float(value)

    if not hasattr(id_block, "id_properties_ui"):
        return

    try:
        ui = id_block.id_properties_ui(name)
        kwargs: dict[str, Any] = {}
        if min_val is not None:
            kwargs["min"] = float(min_val)
        if max_val is not None:
            kwargs["max"] = float(max_val)
        if soft_min is not None:
            kwargs["soft_min"] = float(soft_min)
        elif min_val is not None:
            kwargs["soft_min"] = float(min_val)
        if soft_max is not None:
            kwargs["soft_max"] = float(soft_max)
        elif max_val is not None:
            kwargs["soft_max"] = float(max_val)
        if default is not None:
            kwargs["default"] = float(default)
        if subtype:
            kwargs["subtype"] = subtype
        if description:
            kwargs["description"] = description
        if kwargs:
            ui.update(**kwargs)
    except (TypeError, KeyError, AttributeError):
        pass


# ---------------------------------------------------------------------------
# Slotted Actions / F-Curves Compatibility (Blender 4.2 - 5.0+)
# ---------------------------------------------------------------------------

def get_action_fcurves(anim_data: bpy.types.AnimData | None):
    """Return the F-Curves collection for ``anim_data.action`` on Blender 4.2 - 5.0+.

    - Blender 4.2 - 4.3: uses ``action.fcurves`` directly.
    - Blender 4.4 / 5.0+: resolves the Slotted Action channelbag via
      ``bpy_extras.anim_utils.action_get_channelbag_for_slot`` with a fallback
      traversal through ``action.layers -> strip.channelbags``.
    """
    if anim_data is None:
        return None

    action = getattr(anim_data, "action", None)
    if action is None:
        return None

    # Blender 4.2 - 4.3 (and legacy proxy if present)
    if hasattr(action, "fcurves"):
        return action.fcurves

    # Blender 4.4 / 5.0+ Slotted Actions API
    action_slot = getattr(anim_data, "action_slot", None)
    if action_slot is not None:
        try:
            from bpy_extras import anim_utils

            get_bag = getattr(anim_utils, "action_get_channelbag_for_slot", None)
            if get_bag is not None:
                channelbag = get_bag(action, action_slot)
                if channelbag is not None:
                    return channelbag.fcurves
        except ImportError:
            pass

    # Structural fallback: action.layers -> strip.channelbags -> fcurves
    layers = getattr(action, "layers", None)
    if layers is not None:
        slot_handle = getattr(action_slot, "handle", None) if action_slot is not None else None
        first_fcurves = None
        for layer in layers:
            strips = getattr(layer, "strips", None)
            if strips is None:
                continue
            for strip in strips:
                channelbags = getattr(strip, "channelbags", None)
                if channelbags is None:
                    continue
                for bag in channelbags:
                    bag_fcurves = getattr(bag, "fcurves", None)
                    if bag_fcurves is None:
                        continue
                    if first_fcurves is None:
                        first_fcurves = bag_fcurves
                    if slot_handle is not None and getattr(bag, "slot_handle", None) == slot_handle:
                        return bag_fcurves
        if first_fcurves is not None:
            return first_fcurves

    return None


def find_fcurve(fcurves, data_path: str, index: int = -1):
    """Find an F-Curve matching ``data_path`` (and optional array ``index``)."""
    if fcurves is None:
        return None

    finder = getattr(fcurves, "find", None)
    if finder is not None:
        try:
            if index < 0:
                fc = finder(data_path)
            else:
                fc = finder(data_path, index=index)
            if fc is not None:
                return fc
        except TypeError:
            pass

    for fc in fcurves:
        if fc.data_path == data_path and (index < 0 or fc.array_index == index):
            return fc
    return None


def remove_fcurve(fcurves, fcurve) -> None:
    """Safely remove an F-Curve from an action or channelbag F-Curves collection."""
    if fcurves is None or fcurve is None:
        return
    try:
        fcurves.remove(fcurve)
    except (RuntimeError, ValueError, TypeError):
        pass


def set_active_fcurve(fcurves, target_fc) -> None:
    """Safely mark ``target_fc`` as the active F-Curve."""
    if fcurves is None or target_fc is None:
        return
    try:
        fcurves.active = target_fc
    except (AttributeError, TypeError):
        pass


def get_driver_fcurves(id_block: bpy.types.ID | None):
    """Return the driver F-Curves collection for ``id_block``, or ``None``."""
    if id_block is None:
        return None
    anim_data = getattr(id_block, "animation_data", None)
    if anim_data is None:
        return None
    return getattr(anim_data, "drivers", None)


# ---------------------------------------------------------------------------
# View Layer / Collection Visibility Helpers
# ---------------------------------------------------------------------------

def _iter_layer_collections(layer_col):
    """Yield ``layer_col`` and all of its recursive child LayerCollections."""
    yield layer_col
    for child in getattr(layer_col, "children", ()):
        yield from _iter_layer_collections(child)


def _find_layer_collection(view_layer, collection_name: str):
    """Locate a LayerCollection by its Collection name."""
    root = getattr(view_layer, "layer_collection", None)
    if root is None:
        return None
    for lc in _iter_layer_collections(root):
        if lc.collection.name == collection_name:
            return lc
    return None


# ---------------------------------------------------------------------------
# Safe sound_to_samples Execution
# ---------------------------------------------------------------------------

def _pick_graph_editor_area(context):
    """Pick the safest area to host a temporary Graph Editor context.

    Preference order:
    1. An already-open ``GRAPH_EDITOR`` area (zero switching required).
    2. Any non-``VIEW_3D`` area (e.g., Timeline, Dope Sheet, Properties, Outliner).
    3. Fallback to ``context.area`` (for single-area fullscreen workspaces).
    """
    screen = getattr(context, "screen", None)
    if screen is None and getattr(context, "window", None) is not None:
        screen = context.window.screen

    if screen is not None:
        for area in screen.areas:
            if area.type == "GRAPH_EDITOR":
                return area, False

        for area in screen.areas:
            if area.type != "VIEW_3D":
                return area, True

        if len(screen.areas) > 0:
            return screen.areas[0], True

    if getattr(context, "area", None) is not None:
        return context.area, (context.area.type != "GRAPH_EDITOR")

    return None, False


def _get_window_region(area):
    """Return the primary ``WINDOW`` region of an editor area."""
    if area is None:
        return None
    for region in area.regions:
        if region.type == "WINDOW":
            return region
    return area.regions[0] if len(area.regions) > 0 else None


def bake_sound_to_fcurve(
    context: bpy.types.Context,
    controller_obj: bpy.types.Object,
    data_path: str,
    filepath: str,
    low_hz: float,
    high_hz: float,
    *,
    attack: float = 0.005,
    release: float = 0.18,
    collection_name: str = "BeatSync",
):
    """Isolate a single F-Curve on ``controller_obj`` and bake an audio band into it.

    Safely handles:
    - Blender 4.2 - 5.0+ Slotted Actions F-Curve retrieval and selection isolation
    - Temporary unhide & object selection isolation so Graph Editor sees the curve
    - Frame alignment to ``scene.frame_start`` (where ``sound_to_samples`` begins)
    - Temporary non-3D area switch to ``GRAPH_EDITOR`` via ``ui_type = 'FCURVES'``
      and clean restoration of original ``ui_type``, dopesheet filters, frame,
      object visibility, and selection inside a ``finally`` block.
    """
    abs_path = bpy.path.abspath(filepath)
    if not abs_path or not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Audio file not found: {abs_path or filepath}")

    scene = context.scene
    view_layer = context.view_layer
    win = context.window

    # Preserve current scene/object state
    prev_frame = scene.frame_current
    prev_active = view_layer.objects.active
    prev_selected = list(getattr(context, "selected_objects", ()))
    prev_hide_viewport = controller_obj.hide_viewport
    prev_hide_select = controller_obj.hide_select
    prev_hide_get = controller_obj.hide_get()

    layer_col = _find_layer_collection(view_layer, collection_name)
    prev_lc_exclude = layer_col.exclude if layer_col is not None else None
    prev_lc_hide_vp = layer_col.hide_viewport if layer_col is not None else None
    col_data = layer_col.collection if layer_col is not None else None
    prev_col_hide_vp = col_data.hide_viewport if col_data is not None else None

    area, needs_switch = _pick_graph_editor_area(context)
    if area is None:
        raise RuntimeError("No UI area available to run Graph Editor sound baking.")

    prev_ui_type = getattr(area, "ui_type", None)
    prev_area_type = area.type
    saved_dopesheet: dict[str, Any] = {}
    space = None

    try:
        # 1. Ensure collection and controller are visible and exclusively selected
        if layer_col is not None:
            layer_col.exclude = False
            layer_col.hide_viewport = False
        if col_data is not None:
            col_data.hide_viewport = False

        controller_obj.hide_viewport = False
        controller_obj.hide_select = False
        controller_obj.hide_set(False)

        for obj in list(view_layer.objects):
            try:
                obj.select_set(False)
            except RuntimeError:
                pass
        controller_obj.select_set(True)
        view_layer.objects.active = controller_obj

        # 2. Clear any stale F-Curve for this band and insert a fresh key at frame_start
        existing_fcurves = get_action_fcurves(controller_obj.animation_data)
        if existing_fcurves is not None:
            old_fc = find_fcurve(existing_fcurves, data_path)
            if old_fc is not None:
                remove_fcurve(existing_fcurves, old_fc)

        scene.frame_set(scene.frame_start)
        controller_obj.keyframe_insert(data_path=data_path, frame=scene.frame_start)

        # 3. Isolate F-Curve selection: deselect all, select ONLY target F-Curve
        fcurves = get_action_fcurves(controller_obj.animation_data)
        if fcurves is None:
            raise RuntimeError("Could not access Action F-Curves on BeatSync_Controller.")

        target_fc = find_fcurve(fcurves, data_path)
        if target_fc is None:
            raise RuntimeError(f"Failed to create F-Curve for {data_path}.")

        for fc in fcurves:
            fc.select = False
            fc.hide = False
        target_fc.lock = False
        target_fc.mute = False
        target_fc.select = True
        set_active_fcurve(fcurves, target_fc)

        # 4. Switch area temporarily to Graph Editor and configure dopesheet filters
        if needs_switch:
            if hasattr(area, "ui_type"):
                area.ui_type = "FCURVES"
            else:
                area.type = "GRAPH_EDITOR"

        space = area.spaces.active
        dopesheet = getattr(space, "dopesheet", None)
        if dopesheet is not None:
            for attr, new_val in (
                ("show_hidden", True),
                ("show_only_selected", True),
                ("filter_text", ""),
                ("use_filter_invert", False),
            ):
                if hasattr(dopesheet, attr):
                    saved_dopesheet[attr] = getattr(dopesheet, attr)
                    setattr(dopesheet, attr, new_val)

        region = _get_window_region(area)
        override_kwargs: dict[str, Any] = {"area": area}
        if win is not None:
            override_kwargs["window"] = win
        if region is not None:
            override_kwargs["region"] = region

        # 5. Execute sound_to_samples inside context.temp_override
        sound_op = getattr(bpy.ops.graph, "sound_to_samples", None)
        if sound_op is None:
            sound_op = getattr(bpy.ops.graph, "sound_bake", None)
        if sound_op is None:
            raise RuntimeError("Blender Graph Editor sound_to_samples operator is unavailable.")

        with context.temp_override(**override_kwargs):
            result = sound_op(
                filepath=abs_path,
                low=float(low_hz),
                high=float(high_hz),
                attack=float(attack),
                release=float(release),
            )
            if "CANCELLED" in result:
                raise RuntimeError(
                    f"sound_to_samples cancelled while baking {low_hz:.0f}-{high_hz:.0f} Hz."
                )

    finally:
        # Restore Graph Editor dopesheet filters
        if space is not None and saved_dopesheet:
            dopesheet = getattr(space, "dopesheet", None)
            if dopesheet is not None:
                for attr, orig_val in saved_dopesheet.items():
                    try:
                        setattr(dopesheet, attr, orig_val)
                    except (AttributeError, TypeError):
                        pass

        # Restore original area type / ui_type
        if needs_switch:
            try:
                if prev_ui_type is not None and hasattr(area, "ui_type"):
                    area.ui_type = prev_ui_type
                else:
                    area.type = prev_area_type
            except (AttributeError, TypeError, ValueError):
                area.type = prev_area_type

        # Restore scene frame
        scene.frame_set(prev_frame)

        # Restore selection and active object
        for obj in list(view_layer.objects):
            try:
                obj.select_set(False)
            except RuntimeError:
                pass
        for obj in prev_selected:
            try:
                if obj.name in bpy.data.objects:
                    obj.select_set(True)
            except (RuntimeError, ReferenceError):
                pass
        if prev_active is not None:
            try:
                if prev_active.name in bpy.data.objects:
                    view_layer.objects.active = prev_active
            except (RuntimeError, ReferenceError):
                pass

        # Restore controller and collection visibility
        controller_obj.hide_viewport = prev_hide_viewport
        controller_obj.hide_select = prev_hide_select
        try:
            controller_obj.hide_set(prev_hide_get)
        except RuntimeError:
            pass
        if col_data is not None and prev_col_hide_vp is not None:
            col_data.hide_viewport = prev_col_hide_vp
        if layer_col is not None:
            if prev_lc_hide_vp is not None:
                layer_col.hide_viewport = prev_lc_hide_vp
            if prev_lc_exclude is not None:
                layer_col.exclude = prev_lc_exclude

    # Re-fetch the baked F-Curve cleanly
    fcurves = get_action_fcurves(controller_obj.animation_data)
    return find_fcurve(fcurves, data_path)


# ---------------------------------------------------------------------------
# Peak Normalization & Live Smoothing
# ---------------------------------------------------------------------------

def _read_fcurve_points(fcurve) -> tuple[str, list[tuple[float, float]]]:
    """Read ``(frame, value)`` pairs from ``sampled_points`` or ``keyframe_points``."""
    sampled = getattr(fcurve, "sampled_points", None)
    if sampled is not None and len(sampled) > 0:
        return "sampled", [(float(pt.co[0]), float(pt.co[1])) for pt in sampled]

    kps = getattr(fcurve, "keyframe_points", None)
    if kps is not None and len(kps) > 0:
        return "keyframes", [(float(kp.co[0]), float(kp.co[1])) for kp in kps]

    return "empty", []


def _write_fcurve_values(fcurve, points: list[tuple[float, float]]) -> bool:
    """Write ``(frame, value)`` pairs into an F-Curve (samples or keyframes).

    Returns ``True`` if values were written cleanly.
    """
    if not points:
        return False

    sampled = getattr(fcurve, "sampled_points", None)
    if sampled is not None and len(sampled) == len(points):
        try:
            for pt, (x, y) in zip(sampled, points):
                pt.co = (x, y)
            if hasattr(fcurve, "update"):
                fcurve.update()
            # Verify write took effect (guards against builds with read-only samples)
            peak_idx = max(range(len(points)), key=lambda i: points[i][1])
            expected = points[peak_idx][1]
            actual = float(sampled[peak_idx].co[1])
            if abs(actual - expected) <= 1e-3:
                return True
        except (AttributeError, TypeError, RuntimeError):
            pass

        # Fallback: convert baked samples to editable linear keyframes
        if hasattr(fcurve, "convert_to_keyframes"):
            start_f = int(math.floor(points[0][0]))
            end_f = int(math.ceil(points[-1][0]))
            try:
                fcurve.convert_to_keyframes(start_f, end_f)
            except (RuntimeError, TypeError):
                pass

    kps = getattr(fcurve, "keyframe_points", None)
    if kps is not None:
        if len(kps) == len(points):
            for kp, (x, y) in zip(kps, points):
                kp.co = (x, y)
                if hasattr(kp, "handle_left"):
                    kp.handle_left = (x - 0.33, y)
                if hasattr(kp, "handle_right"):
                    kp.handle_right = (x + 0.33, y)
                if hasattr(kp, "interpolation"):
                    kp.interpolation = "LINEAR"
        else:
            if hasattr(kps, "clear"):
                kps.clear()
            if hasattr(kps, "add"):
                kps.add(len(points))
                for kp, (x, y) in zip(kps, points):
                    kp.co = (x, y)
                    if hasattr(kp, "handle_left"):
                        kp.handle_left = (x - 0.33, y)
                    if hasattr(kp, "handle_right"):
                        kp.handle_right = (x + 0.33, y)
                    if hasattr(kp, "interpolation"):
                        kp.interpolation = "LINEAR"
            elif hasattr(kps, "insert"):
                for x, y in points:
                    kp = kps.insert(x, y, options={"FAST"})
                    if hasattr(kp, "interpolation"):
                        kp.interpolation = "LINEAR"

        if hasattr(fcurve, "update"):
            fcurve.update()
        return True

    return False


def normalize_fcurve(fcurve) -> tuple[float, list[tuple[float, float]]]:
    """Rescale all baked audio samples/keyframes on ``fcurve`` into ``[0.0, 1.0]``.

    Returns ``(peak_value, normalized_points)`` so the caller can cache the raw
    normalized signal for lossless live smoothing.
    """
    if fcurve is None:
        return 0.0, []

    _, points = _read_fcurve_points(fcurve)
    if not points:
        return 0.0, []

    max_val = max(y for _, y in points)
    if max_val <= 1e-8:
        zeroed = [(x, 0.0) for x, _ in points]
        _write_fcurve_values(fcurve, zeroed)
        return 0.0, zeroed

    inv_max = 1.0 / max_val
    normalized = [
        (x, min(1.0, max(0.0, y * inv_max)))
        for x, y in points
    ]
    _write_fcurve_values(fcurve, normalized)
    return max_val, normalized


def _gaussian_smooth_values(values: list[float], amount: float) -> list[float]:
    """Apply a zero-phase Gaussian smoothing kernel proportional to ``amount`` (0..1)."""
    n = len(values)
    if n < 3 or amount <= 1e-4:
        return list(values)

    sigma = max(0.35, amount * 4.5)
    radius = max(1, int(math.ceil(sigma * 2.5)))
    weights = [math.exp(-0.5 * (k / sigma) ** 2) for k in range(-radius, radius + 1)]
    weight_sum = sum(weights)
    weights = [w / weight_sum for w in weights]

    out = [0.0] * n
    for i in range(n):
        acc = 0.0
        for offset, w in enumerate(weights):
            idx = i + offset - radius
            if idx < 0:
                idx = 0
            elif idx >= n:
                idx = n - 1
            acc += values[idx] * w
        out[i] = min(1.0, max(0.0, acc))
    return out


def _available_fmodifier_types() -> set[str]:
    """Inspect Blender's ``FModifier.type`` RNA enum identifiers safely."""
    try:
        prop = bpy.types.FModifier.bl_rna.properties["type"]
        return {item.identifier for item in prop.enum_items}
    except (AttributeError, KeyError, TypeError):
        return set()


def _find_or_create_modifier(fcurve, mod_type: str, name: str):
    """Find an existing F-Curve modifier by name/type or create one."""
    modifiers = getattr(fcurve, "modifiers", None)
    if modifiers is None:
        return None

    for mod in modifiers:
        if getattr(mod, "name", "") == name or (
            getattr(mod, "type", "") == mod_type and getattr(mod, "name", "").startswith(name)
        ):
            return mod

    try:
        mod = modifiers.new(type=mod_type)
        if hasattr(mod, "name"):
            try:
                mod.name = name
            except AttributeError:
                pass
        return mod
    except (TypeError, RuntimeError):
        return None


def apply_fcurve_smoothing(
    fcurve,
    raw_points: Iterable[tuple[float, float]] | None,
    smoothing_amount: float,
) -> None:
    """Apply live, reversible smoothing to a baked band F-Curve.

    If the running Blender build supports a native ``SMOOTH`` F-Curve modifier,
    it creates/updates ``BeatSync_Smooth`` directly. Otherwise (Blender 4.2 - 5.0+),
    it applies zero-phase Gaussian smoothing over ``raw_points`` and maintains a
    ``BeatSync_Smooth`` ``LIMITS`` modifier clamping output cleanly to ``[0.0, 1.0]``.
    """
    if fcurve is None:
        return

    amount = min(1.0, max(0.0, float(smoothing_amount)))
    mod_types = _available_fmodifier_types()

    if "SMOOTH" in mod_types:
        mod = _find_or_create_modifier(fcurve, "SMOOTH", SMOOTH_MODIFIER_NAME)
        if mod is not None:
            mod.mute = amount <= 1e-4
            if hasattr(mod, "influence"):
                mod.influence = amount
            if hasattr(mod, "factor"):
                mod.factor = amount
        if hasattr(fcurve, "update"):
            fcurve.update()
        return

    # Standard Blender 4.2 - 5.0+ path: lossless Gaussian smoothing + LIMITS guard
    if raw_points is not None:
        pts = list(raw_points)
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            smoothed_ys = _gaussian_smooth_values(ys, amount)
            _write_fcurve_values(fcurve, list(zip(xs, smoothed_ys)))

    limits_mod = _find_or_create_modifier(fcurve, "LIMITS", SMOOTH_MODIFIER_NAME)
    if limits_mod is not None:
        limits_mod.use_min_y = True
        limits_mod.min_y = 0.0
        limits_mod.use_max_y = True
        limits_mod.max_y = 1.0
        limits_mod.mute = amount <= 1e-4


# ---------------------------------------------------------------------------
# Video Sequencer Audio Sync (Blender 4.2 - 5.0+)
# ---------------------------------------------------------------------------

def get_sequencer_strips(seq_editor):
    """Return the VSE strips collection on Blender 4.2 - 5.0+.

    Blender 4.4+ introduced ``sequence_editor.strips`` and Blender 5.0 removed
    ``sequence_editor.sequences``.
    """
    if seq_editor is None:
        return None
    if hasattr(seq_editor, "strips"):
        return seq_editor.strips
    return getattr(seq_editor, "sequences", None)


def remove_beatsync_audio_strip(scene: bpy.types.Scene) -> int:
    """Remove any existing ``BeatSync_Audio`` strip(s) from the scene's VSE."""
    seq_editor = getattr(scene, "sequence_editor", None)
    if seq_editor is None:
        return 0

    strips = get_sequencer_strips(seq_editor)
    if strips is None:
        return 0

    removed = 0
    for strip in list(strips):
        if strip.name == AUDIO_STRIP_NAME or strip.name.startswith(f"{AUDIO_STRIP_NAME}."):
            strips.remove(strip)
            removed += 1
    return removed


def sync_audio_to_sequencer(scene: bpy.types.Scene, filepath: str):
    """Load ``filepath`` into the scene's Video Sequencer at ``frame_start``.

    Ensures ``scene.sequence_editor`` exists, removes any previous
    ``BeatSync_Audio`` strip, adds the new sound strip on an unoccupied channel,
    and enables ``scene.use_audio_scrub`` and ``AUDIO_SYNC`` playback.
    """
    abs_path = bpy.path.abspath(filepath)
    if not abs_path or not os.path.isfile(abs_path):
        raise FileNotFoundError(f"Audio file not found: {abs_path or filepath}")

    seq_editor = scene.sequence_editor
    if seq_editor is None:
        seq_editor = scene.sequence_editor_create()

    strips = get_sequencer_strips(seq_editor)
    if strips is None:
        raise RuntimeError("Could not access Video Sequencer strips collection.")

    remove_beatsync_audio_strip(scene)

    # Pick channel 1 if free, otherwise the next available channel above existing strips
    used_channels = {getattr(s, "channel", 1) for s in strips}
    channel = 1
    while channel in used_channels:
        channel += 1

    sound_strip = strips.new_sound(
        name=AUDIO_STRIP_NAME,
        filepath=abs_path,
        channel=channel,
        frame_start=int(scene.frame_start),
    )

    scene.use_audio_scrub = True
    if hasattr(scene, "sync_mode"):
        try:
            scene.sync_mode = "AUDIO_SYNC"
        except (TypeError, ValueError):
            pass

    return sound_strip
