"""Artist-friendly 3D Viewport N-Panel UI, universal right-click menu, and live VU meters."""

import bpy
from bpy.app.handlers import persistent

from . import audio_engine, compat, properties, reactor_engine


_BAND_SHORT_LABELS: dict[str, str] = {
    band_id: label for band_id, label, _dl, _dh, _desc in properties.BAND_DEFINITIONS
}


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
# Universal Right-Click Property Context Menu (Any Slider/Field in Blender)
# ---------------------------------------------------------------------------

class BEATSYNC_MT_button_context_menu(bpy.types.Menu):
    """BeatSync submenu injected into Blender's right-click property context menu"""

    bl_idname = "BEATSYNC_MT_button_context_menu"
    bl_label = "BeatSync"

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        scene = getattr(context, "scene", None)
        ctrl = audio_engine.get_controller(scene) if scene is not None else None
        resolved = compat.resolve_context_property(context)

        if ctrl is None:
            row = layout.row()
            row.enabled = False
            row.label(text="Bake audio in BeatSync panel first", icon="INFO")
            return

        if resolved is None:
            row = layout.row()
            row.enabled = False
            row.label(text="Property is not numeric / drivable", icon="INFO")
            return

        for band_id, label, _dl, _dh, _desc in properties.BAND_DEFINITIONS:
            op = layout.operator(
                "beatsync.link_context_property",
                text=f"Link to {label}",
                icon="LINKED",
            )
            op.band = band_id

        id_block, data_path, array_index, _disp = resolved
        if reactor_engine.is_property_linked(scene, id_block, data_path, array_index):
            layout.separator()
            layout.operator(
                "beatsync.unlink_context_property",
                text="Unlink from BeatSync",
                icon="UNLINKED",
            )


def _draw_button_context_menu(self, context: bpy.types.Context) -> None:
    """Append the BeatSync submenu whenever right-clicking any drivable numeric property."""
    if compat.resolve_context_property(context) is None:
        return
    layout = self.layout
    layout.separator()
    layout.menu("BEATSYNC_MT_button_context_menu", text="BeatSync", icon="SOUND")


# ---------------------------------------------------------------------------
# Universal Linked Properties UIList
# ---------------------------------------------------------------------------

class BEATSYNC_UL_custom_links(bpy.types.UIList):
    """Scrollable list of all universal BeatSync property links in the active scene"""

    bl_idname = "BEATSYNC_UL_custom_links"

    def draw_item(
        self,
        context,
        layout,
        data,
        item,
        icon,
        active_data,
        active_propname,
        index=0,
    ):
        if self.layout_type in {"DEFAULT", "COMPACT"}:
            row = layout.row(align=True)
            band_tag = _BAND_SHORT_LABELS.get(item.band, item.band)
            row.label(text=f"[{band_tag}] {item.label}", icon="DRIVER")
            op = row.operator("beatsync.unlink_custom_link", text="", icon="X", emboss=False)
            op.index = index
        elif self.layout_type == "GRID":
            layout.alignment = "CENTER"
            layout.label(text=item.label, icon="DRIVER")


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
        # 1. Audio Track & Sequencer Setup
        # ===================================================================
        box_audio = layout.box()
        header = box_audio.row()
        header.label(text="1. Audio Track & Analyzer", icon="SOUND")

        col = box_audio.column(align=True)
        col.prop(bs, "audio_filepath", text="")

        opt_row = col.row(align=True)
        opt_row.prop(bs, "sync_to_sequencer")
        opt_row.prop(bs, "match_frame_range", text="Match End")

        col.separator(factor=0.4)
        seq_row = col.row(align=True)
        seq_row.operator(
            "beatsync.setup_sequencer_audio",
            text="Setup in Sequencer",
            icon="SEQUENCE",
        )
        seq_row.operator("beatsync.match_frame_range", text="", icon="PREVIEW_RANGE")
        seq_row.operator("beatsync.remove_sequencer_audio", text="", icon="X")

        active_strip = compat.find_beatsync_audio_strip(scene)
        if active_strip is not None:
            ch = getattr(active_strip, "channel", 1)
            f_start = int(getattr(active_strip, "frame_start", scene.frame_start))
            f_end_raw = getattr(active_strip, "frame_final_end", None)
            if f_end_raw is not None:
                f_end = max(f_start, int(round(f_end_raw)) - 1)
                seq_status = f"Sequencer: Ch {ch} (Frames {f_start}-{f_end})"
            else:
                seq_status = f"Sequencer: Ch {ch} (Active)"
            col.label(text=seq_status, icon="SPEAKER")

            vol_row = col.row(align=True)
            vol_row.prop(bs, "sequencer_volume", text="Volume", slider=True)
            if hasattr(scene, "use_audio"):
                vol_row.prop(scene, "use_audio", text="Mute", toggle=True)

        # Collapsible Sequencer options
        seq_toggle = box_audio.row()
        seq_tri = "DISCLOSURE_TRI_DOWN" if bs.show_sequencer_options else "DISCLOSURE_TRI_RIGHT"
        seq_toggle.prop(bs, "show_sequencer_options", icon=seq_tri, emboss=False)

        if bs.show_sequencer_options:
            sopt = box_audio.column(align=True)
            sopt.prop(bs, "sequencer_channel")
            srow = sopt.row(align=True)
            srow.prop(bs, "sequencer_use_custom_start", text="Custom Start")
            sub_start = srow.row(align=True)
            sub_start.enabled = bs.sequencer_use_custom_start
            sub_start.prop(bs, "sequencer_start_frame", text="")
            sopt.prop(bs, "sequencer_show_waveform")
            sopt.prop(bs, "sequencer_use_cache")
            sopt.prop(bs, "sequencer_configure_render_audio")

        box_audio.separator(factor=0.4)
        bake_col = box_audio.column(align=True)
        btn_row = bake_col.row()
        btn_row.scale_y = 1.4
        btn_row.operator("beatsync.analyze_audio", text="Analyze & Bake Beats", icon="PLAY")

        bake_col.separator(factor=0.4)
        bake_col.prop(bs, "smoothing", slider=True)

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
        # 3. 1-Click Reactor Links & Universal Property Linker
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

        # Universal Property Linker (Modifiers, GeoNodes, Shape Keys, Shaders, Camera, World, etc.)
        box_links.separator(factor=0.5)
        pick_row = box_links.row(align=True)
        pick_row.scale_y = 1.2
        pick_row.operator("beatsync.pick_property", text="Link Any Property...", icon="VIEWZOOM")

        tip_row = box_links.row()
        tip_row.label(text="Tip: Right-click any slider > BeatSync", icon="MOUSE_RMB")

        path_toggle = box_links.row()
        path_icon = "DISCLOSURE_TRI_DOWN" if bs.show_custom_path_box else "DISCLOSURE_TRI_RIGHT"
        path_toggle.prop(bs, "show_custom_path_box", icon=path_icon, emboss=False)

        if bs.show_custom_path_box:
            path_col = box_links.column(align=True)
            path_col.prop(bs, "custom_target_scope", text="Target")
            path_col.prop(bs, "custom_data_path", text="Path")
            path_row = path_col.row(align=True)
            path_row.prop(bs, "custom_array_index", text="Index")
            path_row.operator("beatsync.link_custom_property", text="Link Path", icon="DRIVER")

        # ===================================================================
        # 4. Active Object Tuning, Universal Links & Presets
        # ===================================================================
        box_tune = layout.box()
        box_tune.label(text="4. Tuning & Presets", icon="PREFERENCES")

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
        elif len(bs.custom_links) == 0:
            hint_col = box_tune.column(align=True)
            if active_obj is not None:
                hint_col.label(text=f"Selected: {active_obj.name} (not linked)", icon="INFO")
            else:
                hint_col.label(text="Select a linked object to live-tune.", icon="INFO")

        # Universal Property Links List & Per-Link Live Tuning
        if len(bs.custom_links) > 0:
            box_tune.separator(factor=0.5)
            uni_col = box_tune.column(align=True)
            uni_col.label(text=f"Linked Properties ({len(bs.custom_links)})", icon="DRIVER")
            uni_col.template_list(
                "BEATSYNC_UL_custom_links",
                "",
                bs,
                "custom_links",
                bs,
                "active_link_index",
                rows=min(4, max(2, len(bs.custom_links))),
            )

            idx = bs.active_link_index
            if 0 <= idx < len(bs.custom_links):
                link_item = bs.custom_links[idx]
                tune_sub = uni_col.box()
                tcol = tune_sub.column(align=True)
                tcol.prop(link_item, "band", text="Band")
                tcol.prop(link_item, "base_value", text="Base")
                tcol.prop(link_item, "threshold", text="Threshold (Gate)", slider=True)
                tcol.prop(link_item, "sensitivity", text="Sensitivity")
                b_row = tcol.row(align=True)
                b_row.prop(link_item, "min_val", text="Min")
                b_row.prop(link_item, "max_val", text="Max Boost")
                inv_row = tcol.row(align=True)
                inv_row.prop(link_item, "invert", text="Invert Direction")
                op_un = inv_row.operator("beatsync.unlink_custom_link", text="Unlink", icon="UNLINKED")
                op_un.index = idx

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
    BEATSYNC_MT_button_context_menu,
    BEATSYNC_UL_custom_links,
    BEATSYNC_PT_main_panel,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    if _on_frame_change_redraw not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_on_frame_change_redraw)
    if hasattr(bpy.types, "UI_MT_button_context_menu"):
        bpy.types.UI_MT_button_context_menu.append(_draw_button_context_menu)


def unregister() -> None:
    if hasattr(bpy.types, "UI_MT_button_context_menu"):
        try:
            bpy.types.UI_MT_button_context_menu.remove(_draw_button_context_menu)
        except ValueError:
            pass
    if _on_frame_change_redraw in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_on_frame_change_redraw)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
