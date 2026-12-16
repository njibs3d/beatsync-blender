"""Artist-friendly 3D Viewport N-Panel UI and live VU meters for BeatSync."""

import bpy
from bpy.app.handlers import persistent

from . import audio_engine, properties, reactor_engine


# ---------------------------------------------------------------------------
# Live VU Meter Redraw Handler
# ---------------------------------------------------------------------------

@persistent
def _on_frame_change_redraw(scene: bpy.types.Scene, _depsgraph=None) -> None:
    """Tag 3D Viewport Sidebar regions for redraw during playback so VU meters animate live."""
    if scene is None or properties.CONTROLLER_NAME not in scene.objects:
        return

    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return

    for win in wm.windows:
        screen = getattr(win, "screen", None)
        if screen is None:
            continue
        for area in screen.areas:
            if area.type != "VIEW_3D":
                continue
            for region in area.regions:
                if region.type == "UI":
                    region.tag_redraw()


# ---------------------------------------------------------------------------
# Main Sidebar Panel
# ---------------------------------------------------------------------------

class BEATSYNC_PT_main_panel(bpy.types.Panel):
    """BeatSync 1-Click Audio-to-Keyframe & Beat Reactor Sidebar Panel"""

    bl_label = "BeatSync"
    bl_idname = "BEATSYNC_PT_main_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "BeatSync"

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        scene = context.scene
        bs = scene.beatsync
        ctrl = audio_engine.get_controller(scene)
        selected = reactor_engine.get_valid_selected_objects(context)
        active_obj = getattr(context, "active_object", None)
        if active_obj is not None and active_obj.name == properties.CONTROLLER_NAME:
            active_obj = None

        # ===================================================================
        # 1. Audio Track & Analyzer
        # ===================================================================
        box_audio = layout.box()
        header = box_audio.row()
        header.label(text="1. Audio Track & Analyzer", icon="SOUND")

        col = box_audio.column(align=True)
        col.prop(bs, "audio_filepath", text="")
        col.prop(bs, "sync_to_sequencer")

        col.separator(factor=0.5)
        btn_row = col.row()
        btn_row.scale_y = 1.4
        btn_row.operator("beatsync.analyze_audio", text="Analyze & Bake Beats", icon="PLAY")

        col.separator(factor=0.5)
        col.prop(bs, "smoothing", slider=True)

        if bs.is_baked and bs.last_baked_file:
            status_row = box_audio.row()
            status_row.label(text=f"Baked: {bs.last_baked_file}", icon="CHECKMARK")

        # Collapsible frequency ranges & envelope tuning
        toggle_row = box_audio.row()
        tri_icon = "DISCLOSURE_TRI_DOWN" if bs.show_band_ranges else "DISCLOSURE_TRI_RIGHT"
        toggle_row.prop(bs, "show_band_ranges", icon=tri_icon, emboss=False)

        if bs.show_band_ranges:
            adv_col = box_audio.column(align=True)
            for band_id, label, _dl, _dh, _desc in properties.BAND_DEFINITIONS:
                row = adv_col.row(align=True)
                split = row.split(factor=0.34, align=True)
                split.label(text=label)
                sub = split.row(align=True)
                sub.prop(bs, f"{band_id}_low", text="")
                sub.prop(bs, f"{band_id}_high", text="")
            adv_col.separator(factor=0.4)
            env_row = adv_col.row(align=True)
            env_row.prop(bs, "attack")
            env_row.prop(bs, "release")

        # ===================================================================
        # 2. Live Band Monitor (VU Meters)
        # ===================================================================
        box_vu = layout.box()
        box_vu.label(text="2. Live Band Monitor", icon="GRAPH")

        if ctrl is not None:
            vu_col = box_vu.column(align=True)
            for band_id, label, _dl, _dh, _desc in properties.BAND_DEFINITIONS:
                if band_id in ctrl:
                    row = vu_col.row(align=True)
                    row.prop(ctrl, f'["{band_id}"]', text=label, slider=True)
        else:
            info_col = box_vu.column(align=True)
            info_col.label(text="No audio baked yet.", icon="INFO")
            info_col.label(text="Pick a track & click Analyze.")

        # ===================================================================
        # 3. 1-Click Reactor Links
        # ===================================================================
        box_links = layout.box()
        box_links.label(text="3. 1-Click Reactor Links", icon="LINKED")

        sel_col = box_links.column(align=True)
        sel_col.prop(bs, "active_band", text="Band")

        axis_row = sel_col.row(align=True)
        axis_row.label(text="Axis:")
        axis_btns = axis_row.row(align=True)
        axis_btns.prop(bs, "active_axis", expand=True)

        sel_col.separator(factor=0.6)

        grid = box_links.grid_flow(
            row_major=True,
            columns=2,
            even_columns=True,
            even_rows=True,
            align=True,
        )
        grid.operator("beatsync.link_scale", text="Scale Pulse", icon="FULLSCREEN_ENTER")
        grid.operator("beatsync.link_location", text="Location Bounce", icon="EMPTY_ARROWS")
        grid.operator("beatsync.link_rotation", text="Rotation Kick", icon="FILE_REFRESH")
        grid.operator("beatsync.link_light", text="Light Flash", icon="LIGHT")

        em_row = box_links.row(align=True)
        em_row.operator("beatsync.link_emission", text="Emission Pulse", icon="SHADING_RENDERED")

        # ===================================================================
        # 4. Active Object Tuning & Presets
        # ===================================================================
        box_tune = layout.box()
        box_tune.label(text="4. Active Object Tuning & Presets", icon="PREFERENCES")

        if active_obj is not None and reactor_engine.is_object_linked(active_obj):
            channels = reactor_engine.get_linked_channel_labels(active_obj)
            ch_text = ", ".join(channels) if channels else "Linked"

            obj_col = box_tune.column(align=True)
            obj_col.label(text=f"{active_obj.name} ({ch_text})", icon="LINKED")
            obj_col.prop(active_obj.beatsync, "target_band", text="Band")
            obj_col.separator(factor=0.3)
            obj_col.prop(active_obj.beatsync, "threshold", text="Threshold (Gate)", slider=True)
            obj_col.prop(active_obj.beatsync, "sensitivity", text="Sensitivity")
            row_bounds = obj_col.row(align=True)
            row_bounds.prop(active_obj.beatsync, "min_val", text="Min")
            row_bounds.prop(active_obj.beatsync, "max_val", text="Max Boost")

            obj_col.separator(factor=0.4)
            obj_col.operator("beatsync.unlink_object", text="Unlink Selected", icon="UNLINKED")
        else:
            hint_col = box_tune.column(align=True)
            if active_obj is not None:
                hint_col.label(text=f"Selected: {active_obj.name} (not linked)", icon="INFO")
            else:
                hint_col.label(text="Select a linked object to live-tune.", icon="INFO")

        # Quick Presets
        box_tune.separator(factor=0.6)
        preset_col = box_tune.column(align=True)
        preset_col.label(text="Quick Presets", icon="PRESET")

        has_ctrl = ctrl is not None
        has_sel = len(selected) > 0
        has_light = any(o.type == "LIGHT" and o.data is not None for o in selected)
        has_emission = any(
            reactor_engine.find_emission_socket(getattr(o, "active_material", None))[1] is not None
            for o in selected
        )
        has_camera = any(o.type == "CAMERA" and o.data is not None for o in selected) or (
            scene.camera is not None and scene.camera.data is not None
        )

        row_p1 = preset_col.row(align=True)
        row_p1.enabled = has_ctrl and has_sel
        op1 = row_p1.operator(
            "beatsync.apply_preset",
            text="Sub-Bass Woofer Pump",
            icon="MOD_WAVE",
        )
        op1.preset = "WOOFER_PUMP"

        row_p2 = preset_col.row(align=True)
        row_p2.enabled = has_ctrl and has_light
        op2 = row_p2.operator(
            "beatsync.apply_preset",
            text="Club Strobe Light",
            icon="LIGHT",
        )
        op2.preset = "CLUB_STROBE"

        row_p3 = preset_col.row(align=True)
        row_p3.enabled = has_ctrl and has_emission
        op3 = row_p3.operator(
            "beatsync.apply_preset",
            text="Neon Emission Flicker",
            icon="SHADING_RENDERED",
        )
        op3.preset = "NEON_FLICKER"

        row_p4 = preset_col.row(align=True)
        row_p4.enabled = has_ctrl and has_camera
        op4 = row_p4.operator(
            "beatsync.apply_preset",
            text="Camera Bass Impact",
            icon="CAMERA_DATA",
        )
        op4.preset = "CAMERA_IMPACT"

        # Reset / Clear All
        box_tune.separator(factor=0.8)
        reset_row = box_tune.row()
        reset_row.alert = True
        reset_row.operator("beatsync.reset_all", text="Reset / Clear All BeatSync", icon="TRASH")


CLASSES = (
    BEATSYNC_PT_main_panel,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    if _on_frame_change_redraw not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_on_frame_change_redraw)


def unregister() -> None:
    if _on_frame_change_redraw in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_on_frame_change_redraw)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
