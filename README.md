# BeatSync — 1-Click Audio-to-Keyframe & Beat Reactor

A non-destructive **Blender 4.2 – 5.0+ Extension** for motion designers, music video creators, and short-form animators.

## Features

- **Multi-Band Audio Analyzer (`audio_engine.py`):**
  - Supports `.mp3`, `.wav`, `.ogg`, and `.flac` tracks.
  - Bakes 4 isolated frequency bands onto a clean hidden `BeatSync_Controller` empty inside a `BeatSync` collection:
    - **Sub-Bass** (`20 – 120 Hz`)
    - **Kick** (`120 – 250 Hz`)
    - **Mids / Vocals** (`250 – 2500 Hz`)
    - **Highs / Hi-Hats** (`4000 – 16000 Hz`)
  - Automatically peak-normalizes every band into `0.0 – 1.0`, provides reversible live **Smoothing**, and optionally syncs audio to the **Video Sequencer** with viewport audio scrubbing enabled.
- **1-Click Non-Destructive Reactor Linkers (`reactor_engine.py`):**
  - **Scale Pulse** (Uniform XYZ or single axis `X`/`Y`/`Z`)
  - **Location Bounce** (Z-height hop or X/Y/Z bounce)
  - **Rotation Kick** (radians punch on chosen axis)
  - **Light Flash** (drives `Light.energy`)
  - **Emission Pulse** (drives `Principled BSDF` `Emission Strength` or `Emission` shader `Strength`)
  - All drivers use fast pure-C Simple Expressions (`base + min(max((band - thr) * sens, mn), mx)`) with live per-object `Threshold (Gate)`, `Sensitivity`, `Min Floor`, and `Max Boost` tuning and full baseline restoration on unlink.
- **1-Click Quick Presets (`presets.py`):**
  - **Sub-Bass Woofer Pump**
  - **Club Strobe Light**
  - **Neon Emission Flicker**
  - **Camera Bass Impact** (Z-bounce + FOV lens micro-punch)
- **Live Band Monitor & Artist N-Panel (`ui.py`):**
  - Clean **3D Viewport Sidebar (`N`) → BeatSync** panel with real-time `0.00–1.00` VU meters during playback/scrubbing, active object live tuning, Quick Presets, and **Reset / Clear All BeatSync**.
- **Blender 4.2 – 5.0+ Compatibility (`compat.py`):**
  - Handles both `action.fcurves` (4.2–4.3) and Slotted Actions / channelbags (4.4–5.0+).
  - Handles both `sequence_editor.sequences` (4.2–4.3) and `sequence_editor.strips` (4.4–5.0+).
  - Safely isolates single F-Curves for `bpy.ops.graph.sound_to_samples` via `context.temp_override`.

## Installation

1. Download `beatsync_reactor-1.0.0.zip` from [`dist/`](dist/beatsync_reactor-1.0.0.zip) or the **Releases** page.
2. Open Blender **4.2 – 5.0+**.
3. Go to **Edit → Preferences → Get Extensions → Install from Disk...** (top-right dropdown arrow).
4. Select `beatsync_reactor-1.0.0.zip`.
5. Open the **3D Viewport Sidebar (`N`) → BeatSync**.

## License

GPL-3.0-or-later
