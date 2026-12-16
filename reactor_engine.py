"""1-Click non-destructive driver linkers and clean unlinking for BeatSync."""

import bpy
from bpy.props import EnumProperty, IntProperty, StringProperty

from . import audio_engine, compat, properties


_AXIS_TO_INDICES: dict[str, tuple[int, ...]] = {
    "ALL": (0, 1, 2),
    "X": (0,),
    "Y": (1,),
    "Z": (2,),
}
_INDEX_TO_AXIS: dict[int, str] = {0: "x", 1: "y", 2: "z"}


# ---------------------------------------------------------------------------
# Inspection & Utility Helpers
# ---------------------------------------------------------------------------

def get_valid_selected_objects(context: bpy.types.Context) -> list[bpy.types.Object]:
    """Return selected objects excluding the internal ``BeatSync_Controller``."""
    selected = getattr(context, "selected_objects", None) or ()
    return [obj for obj in selected if obj.name != properties.CONTROLLER_NAME]


def is_object_linked(obj: bpy.types.Object | None) -> bool:
    """Return ``True`` if ``obj`` carries any BeatSync reactor links or properties."""
    if obj is None or obj.name == properties.CONTROLLER_NAME:
        return False
    if "bs_linked_channels" in obj:
        return True
    return any(key.startswith("bs_") for key in obj.keys())


def get_linked_channel_labels(obj: bpy.types.Object) -> list[str]:
    """Return a clean list of human-readable linked channel tags on ``obj``."""
    raw = str(obj.get("bs_linked_channels", ""))
    return [token for token in raw.split(",") if token]


def _record_linked_channel(obj: bpy.types.Object, tag: str) -> None:
    """Append ``tag`` to ``obj['bs_linked_channels']`` without duplicates."""
    tags = get_linked_channel_labels(obj)
    if tag not in tags:
        tags.append(tag)
        obj["bs_linked_channels"] = ",".join(tags)


def find_emission_socket(material: bpy.types.Material | None):
    """Locate an Emission Strength socket on ``material``.

    Prefers the shader actively wired into the Material Output's ``Surface``
    socket, falling back to any ``Principled BSDF`` (``Emission Strength``) or
    ``Emission`` (``Strength``) node in the material's node tree.

    Returns ``(node, socket)`` or ``(None, None)``.
    """
    if material is None or not getattr(material, "use_nodes", False):
        return None, None

    node_tree = getattr(material, "node_tree", None)
    if node_tree is None:
        return None, None

    def _socket_for_node(node):
        if node is None:
            return None
        if node.type == "BSDF_PRINCIPLED":
            return node.inputs.get("Emission Strength")
        if node.type == "EMISSION":
            return node.inputs.get("Strength")
        return None

    # 1. Prefer the active Material Output surface shader
    outputs = [n for n in node_tree.nodes if n.type == "OUTPUT_MATERIAL"]
    outputs.sort(key=lambda n: not getattr(n, "is_active_output", False))
    for out_node in outputs:
        surf = out_node.inputs.get("Surface")
        if surf is not None and surf.is_linked and surf.links:
            src_node = surf.links[0].from_node
            sock = _socket_for_node(src_node)
            if sock is not None:
                return src_node, sock

    # 2. Fallback: first Principled BSDF, then first Emission shader node
    for node in node_tree.nodes:
        if node.type == "BSDF_PRINCIPLED":
            sock = node.inputs.get("Emission Strength")
            if sock is not None:
                return node, sock

    for node in node_tree.nodes:
        if node.type == "EMISSION":
            sock = node.inputs.get("Strength")
            if sock is not None:
                return node, sock

    return None, None


def _ensure_tuning_props(
    obj: bpy.types.Object,
    *,
    threshold: float,
    sensitivity: float,
    min_val: float,
    max_val: float,
    overwrite: bool = False,
) -> None:
    """Create (or optionally update) the live-tunable ``bs_*`` custom properties on ``obj``."""
    specs = (
        ("bs_threshold", threshold, 0.0, 1.0, 0.0, 1.0, "FACTOR", "Gate threshold (0.0 - 1.0)"),
        ("bs_sensitivity", sensitivity, -10000.0, 100000.0, 0.0, 20.0, "NONE", "Beat reaction multiplier"),
        ("bs_min", min_val, -100000.0, 100000.0, -5.0, 5.0, "NONE", "Minimum clamped reaction delta"),
        ("bs_max", max_val, -100000.0, 100000.0, 0.0, 25.0, "NONE", "Maximum clamped reaction delta"),
    )
    for prop_name, val, mn, mx, smn, smx, subtype, desc in specs:
        if overwrite or prop_name not in obj:
            compat.set_custom_float_prop(
                obj,
                prop_name,
                val,
                min_val=mn,
                max_val=mx,
                soft_min=smn,
                soft_max=smx,
                default=val,
                subtype=subtype,
                description=desc,
            )


def _save_base_value_once(obj: bpy.types.Object, base_prop: str, current_value: float) -> None:
    """Store ``current_value`` on ``obj[base_prop]`` only if not already saved.

    Guarantees idempotency: repeated linking never overwrites the user's original
    pre-link transform or shader/light baseline with a driven value.
    """
    if base_prop not in obj:
        compat.set_custom_float_prop(
            obj,
            base_prop,
            current_value,
            default=current_value,
            description="Pre-link baseline value preserved by BeatSync",
        )


def _add_single_prop_var(
    driver: bpy.types.Driver,
    var_name: str,
    target_id: bpy.types.ID,
    data_path: str,
) -> None:
    """Attach a ``SINGLE_PROP`` driver variable targeting ``target_id``."""
    var = driver.variables.new()
    var.name = var_name
    var.type = "SINGLE_PROP"
    target = var.targets[0]
    target.id_type = "OBJECT"
    target.id = target_id
    target.data_path = data_path


def _configure_beatsync_driver(
    fcurve_driver: bpy.types.FCurve,
    obj: bpy.types.Object,
    controller: bpy.types.Object,
    band_id: str,
    base_prop: str,
    *,
    scale_factor: float = 1.0,
) -> None:
    """Populate a driver F-Curve with fast Simple Expression variables and formula.

    Uses ``min(max(...))`` instead of ``bl_math.clamp`` so Blender evaluates the
    driver in pure C without triggering a 'Slow Python expression' warning and
    even when Auto-Run Python Scripts is disabled.
    """
    drv = fcurve_driver.driver
    drv.type = "SCRIPTED"

    # Clear existing variables cleanly
    for var in list(drv.variables):
        drv.variables.remove(var)

    _add_single_prop_var(drv, "band", controller, f'["{band_id}"]')
    _add_single_prop_var(drv, "thr", obj, '["bs_threshold"]')
    _add_single_prop_var(drv, "sens", obj, '["bs_sensitivity"]')
    _add_single_prop_var(drv, "mn", obj, '["bs_min"]')
    _add_single_prop_var(drv, "mx", obj, '["bs_max"]')
    _add_single_prop_var(drv, "base", obj, f'["{base_prop}"]')

    if abs(scale_factor - 1.0) <= 1e-6:
        drv.expression = "base + min(max((band - thr) * sens, mn), mx)"
    else:
        drv.expression = f"base + ({scale_factor:.6g}) * min(max((band - thr) * sens, mn), mx)"


def _attach_driver(
    obj: bpy.types.Object,
    target_id: bpy.types.ID,
    data_path: str,
    array_index: int,
    controller: bpy.types.Object,
    band_id: str,
    base_prop: str,
    current_value: float,
    *,
    scale_factor: float = 1.0,
) -> None:
    """Idempotently replace/create a BeatSync driver on ``target_id``."""
    _save_base_value_once(obj, base_prop, current_value)

    # Remove existing driver on this channel to prevent duplicates
    try:
        if array_index >= 0:
            target_id.driver_remove(data_path, array_index)
        else:
            target_id.driver_remove(data_path)
    except (TypeError, RuntimeError):
        pass

    if array_index >= 0:
        fcu = target_id.driver_add(data_path, array_index)
    else:
        fcu = target_id.driver_add(data_path)

    _configure_beatsync_driver(
        fcu,
        obj,
        controller,
        band_id,
        base_prop,
        scale_factor=scale_factor,
    )
    obj["bs_band"] = band_id
    obj.update_tag()
    if target_id is not obj:
        target_id.update_tag()


def _is_beatsync_driver(fcu, controller: bpy.types.Object | None) -> bool:
    """Return ``True`` if ``fcu`` is a BeatSync-managed driver."""
    drv = getattr(fcu, "driver", None)
    if drv is None:
        return False
    for var in getattr(drv, "variables", ()):
        if var.name == "band" and var.targets:
            tgt_id = var.targets[0].id
            if tgt_id is not None and (
                (controller is not None and tgt_id == controller)
                or getattr(tgt_id, "name", "") == properties.CONTROLLER_NAME
            ):
                return True
    return False


# ---------------------------------------------------------------------------
# Core Link / Update / Unlink Functions
# ---------------------------------------------------------------------------

def link_scale_to_object(
    obj: bpy.types.Object,
    controller: bpy.types.Object,
    band_id: str,
    axis: str = "ALL",
    *,
    threshold: float = 0.25,
    sensitivity: float = 0.5,
    min_val: float = 0.0,
    max_val: float = 1.0,
    overwrite_tuning: bool = False,
) -> None:
    """Drive uniform XYZ or single-axis scale on ``obj`` from ``band_id``."""
    _ensure_tuning_props(
        obj,
        threshold=threshold,
        sensitivity=sensitivity,
        min_val=min_val,
        max_val=max_val,
        overwrite=overwrite_tuning,
    )
    for idx in _AXIS_TO_INDICES.get(axis, (0, 1, 2)):
        ax = _INDEX_TO_AXIS[idx]
        _attach_driver(
            obj=obj,
            target_id=obj,
            data_path="scale",
            array_index=idx,
            controller=controller,
            band_id=band_id,
            base_prop=f"bs_base_scale_{ax}",
            current_value=float(obj.scale[idx]),
        )
    _record_linked_channel(obj, f"Scale({axis})")


def link_location_to_object(
    obj: bpy.types.Object,
    controller: bpy.types.Object,
    band_id: str,
    axis: str = "Z",
    *,
    threshold: float = 0.25,
    sensitivity: float = 1.0,
    min_val: float = 0.0,
    max_val: float = 2.0,
    overwrite_tuning: bool = False,
) -> None:
    """Drive Z-hop or X/Y/Z bounce location on ``obj`` from ``band_id``."""
    _ensure_tuning_props(
        obj,
        threshold=threshold,
        sensitivity=sensitivity,
        min_val=min_val,
        max_val=max_val,
        overwrite=overwrite_tuning,
    )
    for idx in _AXIS_TO_INDICES.get(axis, (2,)):
        ax = _INDEX_TO_AXIS[idx]
        _attach_driver(
            obj=obj,
            target_id=obj,
            data_path="location",
            array_index=idx,
            controller=controller,
            band_id=band_id,
            base_prop=f"bs_base_location_{ax}",
            current_value=float(obj.location[idx]),
        )
    _record_linked_channel(obj, f"Location({axis})")


def link_rotation_to_object(
    obj: bpy.types.Object,
    controller: bpy.types.Object,
    band_id: str,
    axis: str = "Z",
    *,
    threshold: float = 0.25,
    sensitivity: float = 0.785398,
    min_val: float = 0.0,
    max_val: float = 1.570796,
    overwrite_tuning: bool = False,
) -> None:
    """Drive rotational punch (in radians) on ``obj`` from ``band_id``."""
    if obj.rotation_mode in {"QUATERNION", "AXIS_ANGLE"}:
        if "bs_prev_rot_mode" not in obj:
            obj["bs_prev_rot_mode"] = obj.rotation_mode
        obj.rotation_mode = "XYZ"

    _ensure_tuning_props(
        obj,
        threshold=threshold,
        sensitivity=sensitivity,
        min_val=min_val,
        max_val=max_val,
        overwrite=overwrite_tuning,
    )
    for idx in _AXIS_TO_INDICES.get(axis, (2,)):
        ax = _INDEX_TO_AXIS[idx]
        _attach_driver(
            obj=obj,
            target_id=obj,
            data_path="rotation_euler",
            array_index=idx,
            controller=controller,
            band_id=band_id,
            base_prop=f"bs_base_rotation_{ax}",
            current_value=float(obj.rotation_euler[idx]),
        )
    _record_linked_channel(obj, f"Rotation({axis})")


def link_light_to_object(
    obj: bpy.types.Object,
    controller: bpy.types.Object,
    band_id: str,
    *,
    threshold: float = 0.35,
    sensitivity: float | None = None,
    min_val: float = 0.0,
    max_val: float | None = None,
    overwrite_tuning: bool = False,
) -> bool:
    """Drive ``obj.data.energy`` on a Light object from ``band_id``."""
    if obj.type != "LIGHT" or obj.data is None:
        return False

    base_energy = float(obj.get("bs_base_light_energy", obj.data.energy))
    sens = sensitivity if sensitivity is not None else max(base_energy * 2.0, 500.0)
    mx = max_val if max_val is not None else max(base_energy * 4.0, 2000.0)

    _ensure_tuning_props(
        obj,
        threshold=threshold,
        sensitivity=sens,
        min_val=min_val,
        max_val=mx,
        overwrite=overwrite_tuning,
    )
    _attach_driver(
        obj=obj,
        target_id=obj.data,
        data_path="energy",
        array_index=-1,
        controller=controller,
        band_id=band_id,
        base_prop="bs_base_light_energy",
        current_value=base_energy,
    )
    _record_linked_channel(obj, "Light")
    return True


def link_emission_to_object(
    obj: bpy.types.Object,
    controller: bpy.types.Object,
    band_id: str,
    *,
    threshold: float = 0.30,
    sensitivity: float = 8.0,
    min_val: float = 0.0,
    max_val: float = 20.0,
    overwrite_tuning: bool = False,
) -> bool:
    """Drive active material's Principled BSDF or Emission strength socket from ``band_id``."""
    mat = getattr(obj, "active_material", None)
    node, socket = find_emission_socket(mat)
    if mat is None or node is None or socket is None:
        return False

    base_emission = float(obj.get("bs_base_emission", socket.default_value))
    _save_base_value_once(obj, "bs_base_emission", base_emission)

    _ensure_tuning_props(
        obj,
        threshold=threshold,
        sensitivity=sensitivity,
        min_val=min_val,
        max_val=max_val,
        overwrite=overwrite_tuning,
    )

    try:
        socket.driver_remove("default_value")
    except (TypeError, RuntimeError):
        pass

    fcu = socket.driver_add("default_value")
    _configure_beatsync_driver(
        fcu,
        obj,
        controller,
        band_id,
        "bs_base_emission",
    )

    obj["bs_band"] = band_id
    obj["bs_emission_mat"] = mat.name
    obj["bs_emission_node"] = node.name
    obj["bs_emission_socket"] = socket.name
    _record_linked_channel(obj, "Emission")

    obj.update_tag()
    mat.update_tag()
    if mat.node_tree is not None:
        mat.node_tree.update_tag()
    return True


def link_camera_lens_to_object(
    obj: bpy.types.Object,
    controller: bpy.types.Object,
    band_id: str,
    *,
    threshold: float = 0.45,
    sensitivity: float = 0.18,
    min_val: float = 0.0,
    max_val: float = 0.15,
    scale_factor: float = 20.0,
    overwrite_tuning: bool = False,
) -> bool:
    """Drive ``obj.data.lens`` on a Camera object for subtle FOV micro-punch on bass drops."""
    if obj.type != "CAMERA" or obj.data is None:
        return False

    base_lens = float(obj.get("bs_base_camera_lens", obj.data.lens))
    _ensure_tuning_props(
        obj,
        threshold=threshold,
        sensitivity=sensitivity,
        min_val=min_val,
        max_val=max_val,
        overwrite=overwrite_tuning,
    )
    _attach_driver(
        obj=obj,
        target_id=obj.data,
        data_path="lens",
        array_index=-1,
        controller=controller,
        band_id=band_id,
        base_prop="bs_base_camera_lens",
        current_value=base_lens,
        scale_factor=scale_factor,
    )
    _record_linked_channel(obj, "CameraFOV")
    return True


def update_object_driver_band(
    obj: bpy.types.Object,
    new_band_id: str,
    controller: bpy.types.Object,
) -> int:
    """Re-target all BeatSync drivers associated with ``obj`` to ``new_band_id``."""
    updated = 0
    targets: list[bpy.types.ID] = [obj]

    if getattr(obj, "data", None) is not None:
        targets.append(obj.data)

    mat_names = set()
    if getattr(obj, "active_material", None) is not None:
        mat_names.add(obj.active_material.name)
    stored_mat = obj.get("bs_emission_mat")
    if isinstance(stored_mat, str) and stored_mat:
        mat_names.add(stored_mat)

    for mat_name in mat_names:
        mat = bpy.data.materials.get(mat_name)
        if mat is not None and getattr(mat, "node_tree", None) is not None:
            targets.append(mat.node_tree)

    new_path = f'["{new_band_id}"]'
    for target_id in targets:
        drivers = compat.get_driver_fcurves(target_id)
        if drivers is None:
            continue
        for fcu in drivers:
            if not _is_beatsync_driver(fcu, controller):
                continue
            drv = fcu.driver
            for var in drv.variables:
                if var.name == "band" and var.targets:
                    var.targets[0].data_path = new_path
                    updated += 1
            # Re-assigning expression triggers immediate driver dependency rebuild
            drv.expression = drv.expression
        target_id.update_tag()

    return updated


def _remove_beatsync_drivers_from_id(
    target_id: bpy.types.ID | None,
    controller: bpy.types.Object | None,
    owner_obj: bpy.types.Object | None = None,
) -> int:
    """Remove BeatSync drivers from ``target_id`` (optionally scoped to ``owner_obj``)."""
    drivers = compat.get_driver_fcurves(target_id)
    if drivers is None:
        return 0

    removed = 0
    to_remove: list[tuple[str, int]] = []
    for fcu in list(drivers):
        if not _is_beatsync_driver(fcu, controller):
            continue
        if owner_obj is not None and target_id is not owner_obj:
            # Verify this shared data/material driver belongs to owner_obj
            refs_owner = False
            for var in fcu.driver.variables:
                if var.name in {"thr", "sens", "base"} and var.targets:
                    if var.targets[0].id == owner_obj:
                        refs_owner = True
                        break
            if not refs_owner:
                continue
        to_remove.append((fcu.data_path, fcu.array_index))

    for data_path, arr_idx in to_remove:
        try:
            if arr_idx >= 0:
                target_id.driver_remove(data_path, arr_idx)
            else:
                target_id.driver_remove(data_path)
            removed += 1
        except (TypeError, RuntimeError):
            try:
                target_id.driver_remove(data_path)
                removed += 1
            except (TypeError, RuntimeError):
                pass

    if removed and target_id is not None:
        target_id.update_tag()
    return removed


def unlink_single_object(obj: bpy.types.Object) -> int:
    """Remove all BeatSync drivers & ``bs_*`` custom properties from ``obj`` and restore baselines."""
    controller = audio_engine.get_controller()
    removed = 0

    # 1. Remove drivers from Object, Object Data (Light/Camera), and linked Material NodeTree
    removed += _remove_beatsync_drivers_from_id(obj, controller, owner_obj=obj)

    if getattr(obj, "data", None) is not None:
        removed += _remove_beatsync_drivers_from_id(obj.data, controller, owner_obj=obj)

    mat_candidates: list[bpy.types.Material] = []
    stored_mat_name = obj.get("bs_emission_mat")
    if isinstance(stored_mat_name, str) and stored_mat_name:
        mat = bpy.data.materials.get(stored_mat_name)
        if mat is not None:
            mat_candidates.append(mat)
    active_mat = getattr(obj, "active_material", None)
    if active_mat is not None and active_mat not in mat_candidates:
        mat_candidates.append(active_mat)

    for mat in mat_candidates:
        if getattr(mat, "node_tree", None) is not None:
            removed += _remove_beatsync_drivers_from_id(mat.node_tree, controller, owner_obj=obj)

    # 2. Restore pre-link transform baselines
    for idx, ax in _INDEX_TO_AXIS.items():
        if f"bs_base_scale_{ax}" in obj:
            obj.scale[idx] = float(obj[f"bs_base_scale_{ax}"])
        if f"bs_base_location_{ax}" in obj:
            obj.location[idx] = float(obj[f"bs_base_location_{ax}"])
        if f"bs_base_rotation_{ax}" in obj:
            obj.rotation_euler[idx] = float(obj[f"bs_base_rotation_{ax}"])

    if "bs_prev_rot_mode" in obj:
        try:
            obj.rotation_mode = str(obj["bs_prev_rot_mode"])
        except (TypeError, ValueError):
            pass

    # 3. Restore Light energy / Camera lens / Material emission baselines
    if obj.type == "LIGHT" and obj.data is not None and "bs_base_light_energy" in obj:
        obj.data.energy = float(obj["bs_base_light_energy"])
        obj.data.update_tag()

    if obj.type == "CAMERA" and obj.data is not None and "bs_base_camera_lens" in obj:
        obj.data.lens = float(obj["bs_base_camera_lens"])
        obj.data.update_tag()

    if "bs_base_emission" in obj:
        base_em = float(obj["bs_base_emission"])
        node_name = obj.get("bs_emission_node")
        sock_name = obj.get("bs_emission_socket")
        restored_em = False
        for mat in mat_candidates:
            nt = getattr(mat, "node_tree", None)
            if nt is None:
                continue
            if isinstance(node_name, str) and isinstance(sock_name, str):
                node = nt.nodes.get(node_name)
                if node is not None:
                    sock = node.inputs.get(sock_name)
                    if sock is not None:
                        sock.default_value = base_em
                        nt.update_tag()
                        restored_em = True
                        break
            if not restored_em:
                _node, sock = find_emission_socket(mat)
                if sock is not None:
                    sock.default_value = base_em
                    nt.update_tag()
                    restored_em = True
                    break

    # 4. Delete all bs_* custom properties from obj
    for key in [k for k in obj.keys() if k.startswith("bs_")]:
        del obj[key]

    obj.update_tag()
    return removed


# ---------------------------------------------------------------------------
# 1-Click Reactor Link Operators
# ---------------------------------------------------------------------------

class BEATSYNC_OT_link_scale(bpy.types.Operator):
    """Link selected object(s) scale to the active audio frequency band"""

    bl_idname = "beatsync.link_scale"
    bl_label = "Scale Pulse"
    bl_description = "Drive Uniform XYZ or single-axis scale on selected objects with the active audio band"
    bl_options = {"REGISTER", "UNDO"}

    band: EnumProperty(
        name="Band",
        items=properties.BAND_ENUM_ITEMS,
        default="sub_bass",
        options={"SKIP_SAVE"},
    )
    axis: EnumProperty(
        name="Axis",
        items=properties.AXIS_ENUM_ITEMS,
        default="ALL",
        options={"SKIP_SAVE"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        return (
            audio_engine.get_controller(context.scene) is not None
            and len(get_valid_selected_objects(context)) > 0
        )

    def execute(self, context: bpy.types.Context):
        bs = context.scene.beatsync
        ctrl = audio_engine.get_controller(context.scene)
        if ctrl is None:
            self.report({"ERROR"}, "Analyze & Bake an audio track first.")
            return {"CANCELLED"}

        band_id = self.band if self.properties.is_property_set("band") else bs.active_band
        axis = self.axis if self.properties.is_property_set("axis") else bs.active_axis
        targets = get_valid_selected_objects(context)

        for obj in targets:
            link_scale_to_object(obj, ctrl, band_id, axis=axis)

        context.scene.frame_set(context.scene.frame_current)
        self.report({"INFO"}, f"Linked Scale ({axis}) on {len(targets)} object(s) to '{band_id}'.")
        return {"FINISHED"}


class BEATSYNC_OT_link_location(bpy.types.Operator):
    """Link selected object(s) location bounce to the active audio frequency band"""

    bl_idname = "beatsync.link_location"
    bl_label = "Location Bounce"
    bl_description = "Drive Z-height hop or X/Y/Z axis bounce on selected objects with the active audio band"
    bl_options = {"REGISTER", "UNDO"}

    band: EnumProperty(
        name="Band",
        items=properties.BAND_ENUM_ITEMS,
        default="sub_bass",
        options={"SKIP_SAVE"},
    )
    axis: EnumProperty(
        name="Axis",
        items=properties.AXIS_ENUM_ITEMS,
        default="Z",
        options={"SKIP_SAVE"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        return (
            audio_engine.get_controller(context.scene) is not None
            and len(get_valid_selected_objects(context)) > 0
        )

    def execute(self, context: bpy.types.Context):
        bs = context.scene.beatsync
        ctrl = audio_engine.get_controller(context.scene)
        if ctrl is None:
            self.report({"ERROR"}, "Analyze & Bake an audio track first.")
            return {"CANCELLED"}

        band_id = self.band if self.properties.is_property_set("band") else bs.active_band
        axis = self.axis if self.properties.is_property_set("axis") else bs.active_axis
        targets = get_valid_selected_objects(context)

        for obj in targets:
            link_location_to_object(obj, ctrl, band_id, axis=axis)

        context.scene.frame_set(context.scene.frame_current)
        self.report({"INFO"}, f"Linked Location ({axis}) on {len(targets)} object(s) to '{band_id}'.")
        return {"FINISHED"}


class BEATSYNC_OT_link_rotation(bpy.types.Operator):
    """Link selected object(s) rotational kick to the active audio frequency band"""

    bl_idname = "beatsync.link_rotation"
    bl_label = "Rotation Kick"
    bl_description = "Drive rotational punch (radians) on selected objects with the active audio band"
    bl_options = {"REGISTER", "UNDO"}

    band: EnumProperty(
        name="Band",
        items=properties.BAND_ENUM_ITEMS,
        default="punch_kick",
        options={"SKIP_SAVE"},
    )
    axis: EnumProperty(
        name="Axis",
        items=properties.AXIS_ENUM_ITEMS,
        default="Z",
        options={"SKIP_SAVE"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        return (
            audio_engine.get_controller(context.scene) is not None
            and len(get_valid_selected_objects(context)) > 0
        )

    def execute(self, context: bpy.types.Context):
        bs = context.scene.beatsync
        ctrl = audio_engine.get_controller(context.scene)
        if ctrl is None:
            self.report({"ERROR"}, "Analyze & Bake an audio track first.")
            return {"CANCELLED"}

        band_id = self.band if self.properties.is_property_set("band") else bs.active_band
        axis = self.axis if self.properties.is_property_set("axis") else bs.active_axis
        targets = get_valid_selected_objects(context)

        for obj in targets:
            link_rotation_to_object(obj, ctrl, band_id, axis=axis)

        context.scene.frame_set(context.scene.frame_current)
        self.report({"INFO"}, f"Linked Rotation ({axis}) on {len(targets)} object(s) to '{band_id}'.")
        return {"FINISHED"}


class BEATSYNC_OT_link_light(bpy.types.Operator):
    """Link selected Light object(s) energy to the active audio frequency band"""

    bl_idname = "beatsync.link_light"
    bl_label = "Light Flash"
    bl_description = "Drive Light energy on selected Light objects so lights pulse on the beat"
    bl_options = {"REGISTER", "UNDO"}

    band: EnumProperty(
        name="Band",
        items=properties.BAND_ENUM_ITEMS,
        default="punch_kick",
        options={"SKIP_SAVE"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        if audio_engine.get_controller(context.scene) is None:
            return False
        return any(
            obj.type == "LIGHT" and obj.data is not None
            for obj in get_valid_selected_objects(context)
        )

    def execute(self, context: bpy.types.Context):
        bs = context.scene.beatsync
        ctrl = audio_engine.get_controller(context.scene)
        if ctrl is None:
            self.report({"ERROR"}, "Analyze & Bake an audio track first.")
            return {"CANCELLED"}

        band_id = self.band if self.properties.is_property_set("band") else bs.active_band
        lights = [
            obj for obj in get_valid_selected_objects(context)
            if obj.type == "LIGHT" and obj.data is not None
        ]
        if not lights:
            self.report({"WARNING"}, "Select at least one Light object.")
            return {"CANCELLED"}

        linked = sum(1 for obj in lights if link_light_to_object(obj, ctrl, band_id))
        context.scene.frame_set(context.scene.frame_current)
        self.report({"INFO"}, f"Linked Light Energy on {linked} light(s) to '{band_id}'.")
        return {"FINISHED"}


class BEATSYNC_OT_link_emission(bpy.types.Operator):
    """Link active material Emission Strength on selected object(s) to the active audio band"""

    bl_idname = "beatsync.link_emission"
    bl_label = "Emission Pulse"
    bl_description = "Drive Principled BSDF Emission Strength or Emission node Strength on the beat"
    bl_options = {"REGISTER", "UNDO"}

    band: EnumProperty(
        name="Band",
        items=properties.BAND_ENUM_ITEMS,
        default="highs_hats",
        options={"SKIP_SAVE"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        if audio_engine.get_controller(context.scene) is None:
            return False
        return any(
            find_emission_socket(getattr(obj, "active_material", None))[1] is not None
            for obj in get_valid_selected_objects(context)
        )

    def execute(self, context: bpy.types.Context):
        bs = context.scene.beatsync
        ctrl = audio_engine.get_controller(context.scene)
        if ctrl is None:
            self.report({"ERROR"}, "Analyze & Bake an audio track first.")
            return {"CANCELLED"}

        band_id = self.band if self.properties.is_property_set("band") else bs.active_band
        targets = get_valid_selected_objects(context)
        linked = sum(1 for obj in targets if link_emission_to_object(obj, ctrl, band_id))
        if linked == 0:
            self.report(
                {"WARNING"},
                "No Principled BSDF or Emission shader node found on selected object material(s).",
            )
            return {"CANCELLED"}

        context.scene.frame_set(context.scene.frame_current)
        self.report({"INFO"}, f"Linked Material Emission on {linked} object(s) to '{band_id}'.")
        return {"FINISHED"}


class BEATSYNC_OT_unlink_object(bpy.types.Operator):
    """Remove all BeatSync drivers and restore pre-link values on selected object(s)"""

    bl_idname = "beatsync.unlink_object"
    bl_label = "Unlink Selected"
    bl_description = "Remove BeatSync drivers and bs_* custom properties and restore pre-link baselines"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        return any(is_object_linked(obj) for obj in get_valid_selected_objects(context))

    def execute(self, context: bpy.types.Context):
        targets = [obj for obj in get_valid_selected_objects(context) if is_object_linked(obj)]
        if not targets:
            self.report({"WARNING"}, "No BeatSync-linked objects selected.")
            return {"CANCELLED"}

        total_drivers = 0
        for obj in targets:
            total_drivers += unlink_single_object(obj)

        context.scene.frame_set(context.scene.frame_current)
        self.report(
            {"INFO"},
            f"Unlinked {len(targets)} object(s) ({total_drivers} driver(s) removed) and restored baselines.",
        )
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Universal Property Reactor Engine (Any Animatable Property in Blender)
# ---------------------------------------------------------------------------

_COMPONENT_SUFFIXES: tuple[str, ...] = ("X", "Y", "Z", "W")

_SKIP_RNA_PROPS: set[str] = {
    "rna_type",
    "name",
    "type",
    "show_expanded",
    "show_in_editmode",
    "show_on_cage",
    "use_apply_on_spline",
    "is_active",
    "is_override_data",
    "error_location",
    "error_rotation",
    "active",
    "is_valid",
    "enabled",
}

_PICKER_ENUM_CACHE: list[tuple[str, str, str]] = []
_PICKER_TARGET_CACHE: dict[str, tuple[bpy.types.ID, str, int, str]] = {}


def _default_tuning_for_property(
    value_kind: str,
    base_val: float,
) -> tuple[float, float, float, float]:
    """Choose sensible initial ``(threshold, sensitivity, min_val, max_val)`` for any property."""
    if value_kind == "BOOL":
        return (0.50, 2.0, 0.0, 1.0)
    if value_kind == "INT":
        return (0.30, 5.0, 0.0, 10.0)
    if 0.0 <= base_val <= 1.0:
        return (0.25, 0.80, 0.0, 1.0)
    magnitude = max(abs(base_val) * 0.5, 0.5)
    return (0.25, round(magnitude, 4), 0.0, round(magnitude * 2.0, 4))


def _escape_rna_key(name: str) -> str:
    """Escape double quotes inside an RNA bracket key."""
    return name.replace("\\", "\\\\").replace('"', '\\"')


def _find_universal_link_index(
    scene: bpy.types.Scene,
    id_type: str,
    id_name: str,
    parent_type: str,
    parent_name: str,
    data_path: str,
    array_index: int,
) -> int:
    """Return index of an existing ``BeatSyncLinkItem`` matching the target, or ``-1``."""
    bs = scene.beatsync
    for idx, item in enumerate(bs.custom_links):
        if (
            item.id_type == id_type
            and item.id_name == id_name
            and item.parent_type == parent_type
            and item.parent_name == parent_name
            and item.data_path == data_path
            and item.array_index == array_index
        ):
            return idx
    return -1


def is_property_linked(
    scene: bpy.types.Scene | None,
    id_block: bpy.types.ID | None,
    data_path: str,
    array_index: int = -1,
) -> bool:
    """Return ``True`` if ``(id_block, data_path, array_index)`` has a BeatSync link or driver."""
    if scene is None or id_block is None or not data_path:
        return False

    id_type, id_name, parent_type, parent_name = compat.serialize_id_ref(id_block)
    for item in scene.beatsync.custom_links:
        if (
            item.id_type == id_type
            and item.id_name == id_name
            and item.parent_type == parent_type
            and item.parent_name == parent_name
            and item.data_path == data_path
            and (array_index < 0 or item.array_index == array_index)
        ):
            return True

    # Also check raw BeatSync drivers directly on id_block (covers standard Scale/Light/Emission)
    controller = audio_engine.get_controller(scene)
    drivers = compat.get_driver_fcurves(id_block)
    if drivers is not None:
        for fcu in drivers:
            if fcu.data_path == data_path and (array_index < 0 or fcu.array_index == array_index):
                if _is_beatsync_driver(fcu, controller):
                    return True
    return False


def _sync_controller_link_props(controller: bpy.types.Object, item) -> None:
    """Write a universal link's tuning parameters onto ``BeatSync_Controller``."""
    lid = item.link_id
    compat.set_custom_float_prop(controller, f"{lid}_thr", item.threshold, min_val=0.0, max_val=1.0)
    compat.set_custom_float_prop(controller, f"{lid}_sens", item.sensitivity)
    compat.set_custom_float_prop(controller, f"{lid}_mn", item.min_val)
    compat.set_custom_float_prop(controller, f"{lid}_mx", item.max_val)
    compat.set_custom_float_prop(controller, f"{lid}_base", item.base_value)


def _configure_universal_driver(
    fcurve_driver: bpy.types.FCurve,
    controller: bpy.types.Object,
    band_id: str,
    link_id: str,
    *,
    invert: bool = False,
) -> None:
    """Configure a fast pure-C Simple Expression driver backed by ``controller[link_id_*]``."""
    drv = fcurve_driver.driver
    drv.type = "SCRIPTED"

    for var in list(drv.variables):
        drv.variables.remove(var)

    _add_single_prop_var(drv, "band", controller, f'["{band_id}"]')
    _add_single_prop_var(drv, "thr", controller, f'["{link_id}_thr"]')
    _add_single_prop_var(drv, "sens", controller, f'["{link_id}_sens"]')
    _add_single_prop_var(drv, "mn", controller, f'["{link_id}_mn"]')
    _add_single_prop_var(drv, "mx", controller, f'["{link_id}_mx"]')
    _add_single_prop_var(drv, "base", controller, f'["{link_id}_base"]')

    op_sign = "-" if invert else "+"
    drv.expression = f"base {op_sign} min(max((band - thr) * sens, mn), mx)"


def link_any_property(
    scene: bpy.types.Scene,
    id_block: bpy.types.ID,
    data_path: str,
    array_index: int = -1,
    *,
    band_id: str = "sub_bass",
    label: str = "",
    controller: bpy.types.Object | None = None,
    threshold: float | None = None,
    sensitivity: float | None = None,
    min_val: float | None = None,
    max_val: float | None = None,
    invert: bool | None = None,
) -> list:
    """Idempotently link ANY drivable numeric Blender property to a BeatSync audio band.

    Works on Modifiers, Geometry Nodes inputs, Shape Keys, Shader Nodes, Lights,
    Cameras, Constraints, World shaders, Compositor nodes, Scene settings, and
    Custom Properties across Blender 4.2 - 5.0+.
    """
    ctrl = controller or audio_engine.get_controller(scene)
    if ctrl is None:
        raise RuntimeError("BeatSync_Controller not found. Analyze & Bake an audio track first.")

    ok, indices, current_vals, value_kind = compat.inspect_drivable_property(
        id_block, data_path, array_index
    )
    if not ok:
        raise ValueError(f"Property '{data_path}' is not a drivable numeric property.")

    id_type, id_name, parent_type, parent_name = compat.serialize_id_ref(id_block)
    bs = scene.beatsync
    base_label = label or f"{parent_name or id_name} > {data_path}"
    linked_items = []

    for idx, cur_val in zip(indices, current_vals):
        existing_pos = _find_universal_link_index(
            scene, id_type, id_name, parent_type, parent_name, data_path, idx
        )

        if existing_pos >= 0:
            item = bs.custom_links[existing_pos]
            item.band = band_id
            if threshold is not None:
                item.threshold = float(threshold)
            if sensitivity is not None:
                item.sensitivity = float(sensitivity)
            if min_val is not None:
                item.min_val = float(min_val)
            if max_val is not None:
                item.max_val = float(max_val)
            if invert is not None:
                item.invert = bool(invert)
            bs.active_link_index = existing_pos
        else:
            item = bs.custom_links.add()
            link_seq = int(bs.next_link_seq)
            bs.next_link_seq = link_seq + 1
            lid = f"bsl_{link_seq}"

            suffix = ""
            if idx >= 0:
                comp = _COMPONENT_SUFFIXES[idx] if idx < len(_COMPONENT_SUFFIXES) else str(idx)
                suffix = f" [{comp}]"

            def_thr, def_sens, def_mn, def_mx = _default_tuning_for_property(value_kind, cur_val)

            # Set link_id last (after initial defaults) so update callbacks don't fire prematurely
            item.label = f"{base_label}{suffix}"
            item.id_type = id_type
            item.id_name = id_name
            item.parent_type = parent_type
            item.parent_name = parent_name
            item.data_path = data_path
            item.array_index = idx
            item.band = band_id
            item.base_value = float(cur_val)
            item.threshold = float(threshold if threshold is not None else def_thr)
            item.sensitivity = float(sensitivity if sensitivity is not None else def_sens)
            item.min_val = float(min_val if min_val is not None else def_mn)
            item.max_val = float(max_val if max_val is not None else def_mx)
            item.invert = bool(invert) if invert is not None else False
            item.link_id = lid
            bs.active_link_index = len(bs.custom_links) - 1

        _sync_controller_link_props(ctrl, item)

        # Remove any existing driver on this exact channel before attaching
        try:
            if idx >= 0:
                id_block.driver_remove(data_path, idx)
            else:
                id_block.driver_remove(data_path)
        except (TypeError, RuntimeError):
            pass

        if idx >= 0:
            fcu = id_block.driver_add(data_path, idx)
        else:
            fcu = id_block.driver_add(data_path)

        _configure_universal_driver(
            fcu,
            ctrl,
            item.band,
            item.link_id,
            invert=item.invert,
        )
        linked_items.append(item)

    ctrl.update_tag()
    id_block.update_tag()
    return linked_items


def sync_universal_link_item(scene: bpy.types.Scene, item) -> None:
    """Push live edits from a ``BeatSyncLinkItem`` to the controller & target driver."""
    ctrl = audio_engine.get_controller(scene)
    if ctrl is None or not item.link_id:
        return

    _sync_controller_link_props(ctrl, item)
    ctrl.update_tag()

    target_id = compat.resolve_id_ref(
        item.id_type, item.id_name, item.parent_type, item.parent_name
    )
    if target_id is None:
        return

    drivers = compat.get_driver_fcurves(target_id)
    if drivers is not None:
        for fcu in drivers:
            if fcu.data_path == item.data_path and (
                item.array_index < 0 or fcu.array_index == item.array_index
            ):
                _configure_universal_driver(
                    fcu,
                    ctrl,
                    item.band,
                    item.link_id,
                    invert=item.invert,
                )
    target_id.update_tag()


def _cleanup_controller_link_props(controller: bpy.types.Object | None, link_id: str) -> None:
    """Delete ``link_id_*`` custom properties from ``BeatSync_Controller``."""
    if controller is None or not link_id:
        return
    prefix = f"{link_id}_"
    for key in [k for k in controller.keys() if k.startswith(prefix)]:
        del controller[key]


def unlink_universal_link_at(scene: bpy.types.Scene, index: int) -> bool:
    """Remove the universal BeatSync link at ``index`` and restore its baseline value."""
    bs = scene.beatsync
    if index < 0 or index >= len(bs.custom_links):
        return False

    item = bs.custom_links[index]
    ctrl = audio_engine.get_controller(scene)
    target_id = compat.resolve_id_ref(
        item.id_type, item.id_name, item.parent_type, item.parent_name
    )

    if target_id is not None:
        try:
            if item.array_index >= 0:
                target_id.driver_remove(item.data_path, item.array_index)
            else:
                target_id.driver_remove(item.data_path)
        except (TypeError, RuntimeError):
            try:
                target_id.driver_remove(item.data_path)
            except (TypeError, RuntimeError):
                pass

        compat.write_property_value(target_id, item.data_path, item.array_index, item.base_value)
        target_id.update_tag()

    _cleanup_controller_link_props(ctrl, item.link_id)
    bs.custom_links.remove(index)
    if bs.active_link_index >= len(bs.custom_links):
        bs.active_link_index = max(0, len(bs.custom_links) - 1)

    if ctrl is not None:
        ctrl.update_tag()
    return True


def unlink_property_target(
    scene: bpy.types.Scene,
    id_block: bpy.types.ID,
    data_path: str,
    array_index: int = -1,
) -> int:
    """Unlink any BeatSync universal link(s) or direct driver on ``(id_block, data_path, array_index)``."""
    id_type, id_name, parent_type, parent_name = compat.serialize_id_ref(id_block)
    bs = scene.beatsync
    removed = 0

    matching_indices = [
        idx
        for idx, item in enumerate(bs.custom_links)
        if (
            item.id_type == id_type
            and item.id_name == id_name
            and item.parent_type == parent_type
            and item.parent_name == parent_name
            and item.data_path == data_path
            and (array_index < 0 or item.array_index == array_index)
        )
    ]

    for idx in reversed(matching_indices):
        if unlink_universal_link_at(scene, idx):
            removed += 1

    # Fallback: if the property was driven by a standard object linker, remove that driver too
    if removed == 0:
        ctrl = audio_engine.get_controller(scene)
        drivers = compat.get_driver_fcurves(id_block)
        if drivers is not None:
            for fcu in list(drivers):
                if fcu.data_path == data_path and (array_index < 0 or fcu.array_index == array_index):
                    if _is_beatsync_driver(fcu, ctrl):
                        try:
                            if fcu.array_index >= 0:
                                id_block.driver_remove(fcu.data_path, fcu.array_index)
                            else:
                                id_block.driver_remove(fcu.data_path)
                            removed += 1
                        except (TypeError, RuntimeError):
                            pass
            if removed:
                id_block.update_tag()

    return removed


def unlink_all_universal_links(scene: bpy.types.Scene) -> int:
    """Remove and restore every universal BeatSync property link in ``scene``."""
    count = 0
    while len(scene.beatsync.custom_links) > 0:
        if unlink_universal_link_at(scene, len(scene.beatsync.custom_links) - 1):
            count += 1
        else:
            break
    return count


def resolve_scope_datablock(context: bpy.types.Context, scope: str):
    """Resolve ``scene.beatsync.custom_target_scope`` into its target Blender ``ID``."""
    scene = context.scene
    obj = getattr(context, "active_object", None)
    if obj is not None and obj.name == properties.CONTROLLER_NAME:
        obj = None

    if scope == "OBJECT":
        return obj
    if scope == "OBJECT_DATA":
        return getattr(obj, "data", None) if obj is not None else None
    if scope == "MATERIAL":
        mat = getattr(obj, "active_material", None) if obj is not None else None
        return getattr(mat, "node_tree", None) if mat is not None and getattr(mat, "use_nodes", False) else None
    if scope == "SHAPE_KEYS":
        data = getattr(obj, "data", None) if obj is not None else None
        return getattr(data, "shape_keys", None) if data is not None else None
    if scope == "WORLD":
        world = getattr(scene, "world", None)
        return getattr(world, "node_tree", None) if world is not None and getattr(world, "use_nodes", False) else None
    if scope == "COMPOSITOR":
        return compat.get_scene_compositor_node_tree(scene)
    if scope == "SCENE":
        return scene
    return None


def _collect_rna_numeric_props(struct_obj) -> list[tuple[str, str]]:
    """Return ``(identifier, display_name)`` pairs for animatable numeric RNA props on ``struct_obj``."""
    results: list[tuple[str, str]] = []
    bl_rna = getattr(struct_obj, "bl_rna", None)
    if bl_rna is None:
        return results

    for prop in getattr(bl_rna, "properties", ()):
        ident = getattr(prop, "identifier", "")
        if not ident or ident in _SKIP_RNA_PROPS:
            continue
        if getattr(prop, "is_readonly", False) or getattr(prop, "is_hidden", False):
            continue
        if getattr(prop, "type", "") not in {"FLOAT", "INT", "BOOLEAN"}:
            continue
        if hasattr(prop, "is_animatable") and not prop.is_animatable:
            continue
        name = getattr(prop, "name", ident) or ident
        results.append((ident, name))
    return results


def _collect_node_tree_sockets(
    node_tree,
    prefix_label: str,
    entries: list[tuple[bpy.types.ID, str, int, str]],
) -> None:
    """Append all unlinked numeric input sockets from ``node_tree`` to ``entries``."""
    if node_tree is None:
        return
    for node in getattr(node_tree, "nodes", ()):
        node_key = _escape_rna_key(node.name)
        node_label = getattr(node, "label", "") or node.name
        for sock_idx, sock in enumerate(getattr(node, "inputs", ())):
            if getattr(sock, "is_linked", False):
                continue
            if not hasattr(sock, "default_value"):
                continue
            path = f'nodes["{node_key}"].inputs[{sock_idx}].default_value'
            ok, _indices, _vals, _kind = compat.inspect_drivable_property(node_tree, path, -1)
            if ok:
                entries.append((node_tree, path, -1, f"{prefix_label}: {node_label} > {sock.name}"))


def discover_drivable_properties(
    context: bpy.types.Context,
) -> list[tuple[bpy.types.ID, str, int, str]]:
    """Discover animatable numeric properties on the active object, its data, materials, world, and compositor."""
    entries: list[tuple[bpy.types.ID, str, int, str]] = []
    scene = context.scene
    obj = getattr(context, "active_object", None)
    if obj is not None and obj.name == properties.CONTROLLER_NAME:
        obj = None

    if obj is not None:
        # 1. Modifiers (including Geometry Nodes modifier inputs)
        for mod in getattr(obj, "modifiers", ()):
            mod_key = _escape_rna_key(mod.name)
            if getattr(mod, "type", "") == "NODES" and getattr(mod, "node_group", None) is not None:
                interface = getattr(mod.node_group, "interface", None)
                items_tree = getattr(interface, "items_tree", ()) if interface is not None else ()
                for item in items_tree:
                    if getattr(item, "in_out", "") != "INPUT":
                        continue
                    ident = getattr(item, "identifier", "")
                    if not ident:
                        continue
                    path = f'modifiers["{mod_key}"]["{_escape_rna_key(ident)}"]'
                    ok, _ind, _vals, _kind = compat.inspect_drivable_property(obj, path, -1)
                    if ok:
                        entries.append((obj, path, -1, f"GeoNodes: {mod.name} > {item.name}"))
            else:
                for prop_id, prop_name in _collect_rna_numeric_props(mod):
                    path = f'modifiers["{mod_key}"].{prop_id}'
                    ok, _ind, _vals, _kind = compat.inspect_drivable_property(obj, path, -1)
                    if ok:
                        entries.append((obj, path, -1, f"Modifier: {mod.name} > {prop_name}"))

        # 2. Shape Keys
        data = getattr(obj, "data", None)
        shape_keys = getattr(data, "shape_keys", None) if data is not None else None
        if shape_keys is not None:
            for kb in getattr(shape_keys, "key_blocks", ()):
                if kb.name == "Basis":
                    continue
                path = f'key_blocks["{_escape_rna_key(kb.name)}"].value'
                ok, _ind, _vals, _kind = compat.inspect_drivable_property(shape_keys, path, -1)
                if ok:
                    entries.append((shape_keys, path, -1, f"Shape Key: {kb.name} > Value"))

        # 3. Constraints
        for con in getattr(obj, "constraints", ()):
            con_key = _escape_rna_key(con.name)
            for prop_id, prop_name in _collect_rna_numeric_props(con):
                path = f'constraints["{con_key}"].{prop_id}'
                ok, _ind, _vals, _kind = compat.inspect_drivable_property(obj, path, -1)
                if ok:
                    entries.append((obj, path, -1, f"Constraint: {con.name} > {prop_name}"))

        # 4. Object Data properties (Camera, Light, Curve, Text, Mesh, etc.)
        if data is not None:
            data_tag = obj.type.capitalize()
            for prop_id, prop_name in _collect_rna_numeric_props(data):
                ok, _ind, _vals, _kind = compat.inspect_drivable_property(data, prop_id, -1)
                if ok:
                    entries.append((data, prop_id, -1, f"{data_tag}: {prop_name}"))
            # Camera Depth of Field sub-properties
            dof = getattr(data, "dof", None)
            if dof is not None:
                for prop_id, prop_name in _collect_rna_numeric_props(dof):
                    path = f"dof.{prop_id}"
                    ok, _ind, _vals, _kind = compat.inspect_drivable_property(data, path, -1)
                    if ok:
                        entries.append((data, path, -1, f"Camera DOF: {prop_name}"))

        # 5. Active Material Shader Node sockets
        mat = getattr(obj, "active_material", None)
        if mat is not None and getattr(mat, "use_nodes", False):
            _collect_node_tree_sockets(getattr(mat, "node_tree", None), f"Mat ({mat.name})", entries)

        # 6. User Custom Properties on Active Object
        for key in obj.keys():
            if key.startswith("bs_") or key.startswith("_"):
                continue
            path = f'["{_escape_rna_key(key)}"]'
            ok, _ind, _vals, _kind = compat.inspect_drivable_property(obj, path, -1)
            if ok:
                entries.append((obj, path, -1, f"Custom Prop: {obj.name}['{key}']"))

    # 7. World Shader Node sockets
    world = getattr(scene, "world", None)
    if world is not None and getattr(world, "use_nodes", False):
        _collect_node_tree_sockets(getattr(world, "node_tree", None), "World", entries)

    # 8. Scene Compositor Node sockets (4.2-4.5 and 5.0+)
    comp_tree = compat.get_scene_compositor_node_tree(scene)
    if comp_tree is not None:
        _collect_node_tree_sockets(comp_tree, "Compositor", entries)

    return entries


def _picker_enum_items_callback(self, context: bpy.types.Context):
    """Dynamic EnumProperty callback populating searchable drivable properties."""
    global _PICKER_ENUM_CACHE, _PICKER_TARGET_CACHE
    _PICKER_ENUM_CACHE = []
    _PICKER_TARGET_CACHE = {}

    if context is None or getattr(context, "scene", None) is None:
        _PICKER_ENUM_CACHE = [("NONE", "No Properties Found", "")]
        return _PICKER_ENUM_CACHE

    discovered = discover_drivable_properties(context)
    if not discovered:
        _PICKER_ENUM_CACHE = [("NONE", "No Drivable Properties Found", "Select an object or add modifiers/materials")]
        return _PICKER_ENUM_CACHE

    for idx, (id_block, data_path, arr_idx, label) in enumerate(discovered):
        token = str(idx)
        _PICKER_TARGET_CACHE[token] = (id_block, data_path, arr_idx, label)
        _PICKER_ENUM_CACHE.append((token, label, f"Drive {data_path} with BeatSync"))

    return _PICKER_ENUM_CACHE


# ---------------------------------------------------------------------------
# Universal Property Reactor Operators
# ---------------------------------------------------------------------------

class BEATSYNC_OT_link_context_property(bpy.types.Operator):
    """Link any hovered/right-clicked property anywhere in Blender to a BeatSync audio band"""

    bl_idname = "beatsync.link_context_property"
    bl_label = "Link Property to BeatSync"
    bl_description = "Drive this property live with a baked BeatSync audio frequency band"
    bl_options = {"REGISTER", "UNDO"}

    band: EnumProperty(
        name="Band",
        items=properties.BAND_ENUM_ITEMS,
        default="sub_bass",
        options={"SKIP_SAVE"},
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        if audio_engine.get_controller(context.scene) is None:
            return False
        return compat.resolve_context_property(context) is not None

    def execute(self, context: bpy.types.Context):
        resolved = compat.resolve_context_property(context)
        if resolved is None:
            self.report({"WARNING"}, "No drivable numeric property found under cursor.")
            return {"CANCELLED"}

        id_block, data_path, array_index, label = resolved
        scene = context.scene
        band_id = self.band if self.properties.is_property_set("band") else scene.beatsync.active_band

        try:
            items = link_any_property(
                scene=scene,
                id_block=id_block,
                data_path=data_path,
                array_index=array_index,
                band_id=band_id,
                label=label,
            )
        except Exception as exc:
            self.report({"ERROR"}, f"Could not link property: {exc}")
            return {"CANCELLED"}

        scene.frame_set(scene.frame_current)
        self.report({"INFO"}, f"Linked '{label}' ({len(items)} channel(s)) to BeatSync '{band_id}'.")
        return {"FINISHED"}


class BEATSYNC_OT_unlink_context_property(bpy.types.Operator):
    """Unlink a BeatSync driver from the right-clicked property and restore its baseline"""

    bl_idname = "beatsync.unlink_context_property"
    bl_label = "Unlink Property from BeatSync"
    bl_description = "Remove the BeatSync driver from this property and restore its pre-link value"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        resolved = compat.resolve_context_property(context)
        if resolved is None:
            return False
        id_block, data_path, array_index, _label = resolved
        return is_property_linked(context.scene, id_block, data_path, array_index)

    def execute(self, context: bpy.types.Context):
        resolved = compat.resolve_context_property(context)
        if resolved is None:
            return {"CANCELLED"}

        id_block, data_path, array_index, label = resolved
        removed = unlink_property_target(context.scene, id_block, data_path, array_index)
        context.scene.frame_set(context.scene.frame_current)
        self.report({"INFO"}, f"Unlinked '{label}' ({removed} channel(s) restored).")
        return {"FINISHED"}


class BEATSYNC_OT_link_custom_property(bpy.types.Operator):
    """Link any property specified by target scope and RNA data path to BeatSync"""

    bl_idname = "beatsync.link_custom_property"
    bl_label = "Link Custom Data Path"
    bl_description = "Drive any numeric Blender RNA data path with the active BeatSync band"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        bs = context.scene.beatsync
        return (
            audio_engine.get_controller(context.scene) is not None
            and bool(bs.custom_data_path.strip())
            and resolve_scope_datablock(context, bs.custom_target_scope) is not None
        )

    def execute(self, context: bpy.types.Context):
        scene = context.scene
        bs = scene.beatsync
        data_path = bs.custom_data_path.strip()
        target_id = resolve_scope_datablock(context, bs.custom_target_scope)

        if target_id is None:
            self.report({"ERROR"}, f"No active datablock found for scope '{bs.custom_target_scope}'.")
            return {"CANCELLED"}

        try:
            items = link_any_property(
                scene=scene,
                id_block=target_id,
                data_path=data_path,
                array_index=int(bs.custom_array_index),
                band_id=bs.active_band,
            )
        except Exception as exc:
            self.report({"ERROR"}, f"Invalid data path '{data_path}': {exc}")
            return {"CANCELLED"}

        scene.frame_set(scene.frame_current)
        self.report(
            {"INFO"},
            f"Linked '{data_path}' ({len(items)} channel(s)) to '{bs.active_band}'.",
        )
        return {"FINISHED"}


class BEATSYNC_OT_pick_property(bpy.types.Operator):
    """Search and link any modifier, shape key, constraint, shader, camera, light, world, or compositor property"""

    bl_idname = "beatsync.pick_property"
    bl_label = "Link Any Property..."
    bl_description = (
        "Search and link any modifier, Geometry Nodes input, Shape Key, Constraint, "
        "Shader socket, Camera/Light setting, World, or Compositor property to the beat"
    )
    bl_options = {"REGISTER", "UNDO"}
    bl_property = "prop_choice"

    prop_choice: EnumProperty(
        name="Property",
        description="Select any drivable numeric property to link to BeatSync",
        items=_picker_enum_items_callback,
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        return audio_engine.get_controller(context.scene) is not None

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event):
        context.window_manager.invoke_search_popup(self)
        return {"RUNNING_MODAL"}

    def execute(self, context: bpy.types.Context):
        if self.prop_choice == "NONE" or self.prop_choice not in _PICKER_TARGET_CACHE:
            self.report({"WARNING"}, "No drivable property selected.")
            return {"CANCELLED"}

        id_block, data_path, arr_idx, label = _PICKER_TARGET_CACHE[self.prop_choice]
        scene = context.scene
        band_id = scene.beatsync.active_band

        try:
            items = link_any_property(
                scene=scene,
                id_block=id_block,
                data_path=data_path,
                array_index=arr_idx,
                band_id=band_id,
                label=label,
            )
        except Exception as exc:
            self.report({"ERROR"}, f"Could not link '{label}': {exc}")
            return {"CANCELLED"}

        scene.frame_set(scene.frame_current)
        self.report({"INFO"}, f"Linked '{label}' ({len(items)} channel(s)) to '{band_id}'.")
        return {"FINISHED"}


class BEATSYNC_OT_unlink_custom_link(bpy.types.Operator):
    """Remove a universal BeatSync property link and restore its baseline value"""

    bl_idname = "beatsync.unlink_custom_link"
    bl_label = "Unlink Property"
    bl_description = "Remove this BeatSync property driver and restore its pre-link value"
    bl_options = {"REGISTER", "UNDO"}

    index: IntProperty(
        name="Link Index",
        description="Index in scene.beatsync.custom_links (-1 uses active_link_index)",
        default=-1,
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        return len(context.scene.beatsync.custom_links) > 0

    def execute(self, context: bpy.types.Context):
        scene = context.scene
        idx = self.index if self.index >= 0 else scene.beatsync.active_link_index
        if not unlink_universal_link_at(scene, idx):
            self.report({"WARNING"}, "Could not unlink the specified BeatSync property.")
            return {"CANCELLED"}

        scene.frame_set(scene.frame_current)
        self.report({"INFO"}, "Unlinked BeatSync property and restored baseline.")
        return {"FINISHED"}


CLASSES = (
    BEATSYNC_OT_link_scale,
    BEATSYNC_OT_link_location,
    BEATSYNC_OT_link_rotation,
    BEATSYNC_OT_link_light,
    BEATSYNC_OT_link_emission,
    BEATSYNC_OT_unlink_object,
    BEATSYNC_OT_link_context_property,
    BEATSYNC_OT_unlink_context_property,
    BEATSYNC_OT_link_custom_property,
    BEATSYNC_OT_pick_property,
    BEATSYNC_OT_unlink_custom_link,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister() -> None:
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
