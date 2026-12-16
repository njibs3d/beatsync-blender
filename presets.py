"""1-Click motion and visual presets for instant beat-reactive setups."""

import bpy
from bpy.props import EnumProperty

from . import audio_engine, reactor_engine


PRESET_ENUM_ITEMS: tuple[tuple[str, str, str], ...] = (
    (
        "WOOFER_PUMP",
        "Sub-Bass Woofer Pump",
        "Link Sub-Bass to uniform XYZ scale (+0.25 punch, 0.35 threshold) for speakers, logos, and hero props",
    ),
    (
        "CLUB_STROBE",
        "Club Strobe Light",
        "Link Kick to Light energy with a high 0.60 gate threshold and sharp flash sensitivity",
    ),
    (
        "NEON_FLICKER",
        "Neon Emission Flicker",
        "Link Highs/Hi-Hats to Material Emission Strength for reactive neon and synth shimmer",
    ),
    (
        "CAMERA_IMPACT",
        "Camera Bass Impact",
        "Link Sub-Bass to Camera Z-location and FOV focal-length micro-punch on heavy drops",
    ),
)


class BEATSYNC_OT_apply_preset(bpy.types.Operator):
    """Apply a 1-Click BeatSync motion or visual preset to the current selection"""

    bl_idname = "beatsync.apply_preset"
    bl_label = "Apply BeatSync Preset"
    bl_description = "Apply an instant, live-tunable beat-reactive preset to selected object(s)"
    bl_options = {"REGISTER", "UNDO"}

    preset: EnumProperty(
        name="Preset",
        description="BeatSync quick setup preset to apply",
        items=PRESET_ENUM_ITEMS,
        default="WOOFER_PUMP",
    )

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if context is None or context.scene is None:
            return False
        if audio_engine.get_controller(context.scene) is None:
            return False
        has_selected = len(reactor_engine.get_valid_selected_objects(context)) > 0
        has_scene_camera = getattr(context.scene, "camera", None) is not None
        return has_selected or has_scene_camera

    def execute(self, context: bpy.types.Context):
        scene = context.scene
        ctrl = audio_engine.get_controller(scene)
        if ctrl is None:
            self.report({"ERROR"}, "Analyze & Bake an audio track first.")
            return {"CANCELLED"}

        selected = reactor_engine.get_valid_selected_objects(context)

        if self.preset == "WOOFER_PUMP":
            if not selected:
                self.report({"WARNING"}, "Select at least one object for Sub-Bass Woofer Pump.")
                return {"CANCELLED"}

            for obj in selected:
                reactor_engine.link_scale_to_object(
                    obj,
                    ctrl,
                    band_id="sub_bass",
                    axis="ALL",
                    threshold=0.35,
                    sensitivity=0.40,
                    min_val=0.0,
                    max_val=0.25,
                    overwrite_tuning=True,
                )

            scene.frame_set(scene.frame_current)
            self.report(
                {"INFO"},
                f"Applied Sub-Bass Woofer Pump to {len(selected)} object(s).",
            )
            return {"FINISHED"}

        if self.preset == "CLUB_STROBE":
            lights = [obj for obj in selected if obj.type == "LIGHT" and obj.data is not None]
            if not lights:
                self.report({"WARNING"}, "Select at least one Light object for Club Strobe Light.")
                return {"CANCELLED"}

            for obj in lights:
                base_energy = float(obj.get("bs_base_light_energy", obj.data.energy))
                reactor_engine.link_light_to_object(
                    obj,
                    ctrl,
                    band_id="punch_kick",
                    threshold=0.60,
                    sensitivity=max(base_energy * 5.0, 1500.0),
                    min_val=0.0,
                    max_val=max(base_energy * 6.0, 3000.0),
                    overwrite_tuning=True,
                )

            scene.frame_set(scene.frame_current)
            self.report(
                {"INFO"},
                f"Applied Club Strobe Light to {len(lights)} light(s).",
            )
            return {"FINISHED"}

        if self.preset == "NEON_FLICKER":
            mat_objs = [
                obj for obj in selected
                if reactor_engine.find_emission_socket(getattr(obj, "active_material", None))[1] is not None
            ]
            if not mat_objs:
                self.report(
                    {"WARNING"},
                    "Select an object whose active material has a Principled BSDF or Emission node.",
                )
                return {"CANCELLED"}

            for obj in mat_objs:
                reactor_engine.link_emission_to_object(
                    obj,
                    ctrl,
                    band_id="highs_hats",
                    threshold=0.30,
                    sensitivity=12.0,
                    min_val=0.0,
                    max_val=15.0,
                    overwrite_tuning=True,
                )

            scene.frame_set(scene.frame_current)
            self.report(
                {"INFO"},
                f"Applied Neon Emission Flicker to {len(mat_objs)} object(s).",
            )
            return {"FINISHED"}

        if self.preset == "CAMERA_IMPACT":
            cameras = [obj for obj in selected if obj.type == "CAMERA" and obj.data is not None]
            if not cameras and scene.camera is not None and scene.camera.data is not None:
                cameras = [scene.camera]

            if not cameras:
                self.report(
                    {"WARNING"},
                    "Select a Camera or set an active Scene Camera for Camera Bass Impact.",
                )
                return {"CANCELLED"}

            for cam in cameras:
                reactor_engine.link_location_to_object(
                    cam,
                    ctrl,
                    band_id="sub_bass",
                    axis="Z",
                    threshold=0.45,
                    sensitivity=0.18,
                    min_val=0.0,
                    max_val=0.15,
                    overwrite_tuning=True,
                )
                reactor_engine.link_camera_lens_to_object(
                    cam,
                    ctrl,
                    band_id="sub_bass",
                    threshold=0.45,
                    sensitivity=0.18,
                    min_val=0.0,
                    max_val=0.15,
                    scale_factor=20.0,
                    overwrite_tuning=False,
                )

            scene.frame_set(scene.frame_current)
            self.report(
                {"INFO"},
                f"Applied Camera Bass Impact (Z-Bounce + FOV Punch) to {len(cameras)} camera(s).",
            )
            return {"FINISHED"}

        self.report({"ERROR"}, f"Unknown preset: {self.preset}")
        return {"CANCELLED"}


CLASSES = (
    BEATSYNC_OT_apply_preset,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister() -> None:
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
