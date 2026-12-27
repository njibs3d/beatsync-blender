# BeatSync — 1-Click Audio-to-Keyframe & Beat Reactor

A non-destructive **Blender 4.2 – 5.0+ Extension** for motion designers, music video creators, and short-form animators.

## Features

- **Automatic Video Sequencer Audio Setup (`audio_engine.py`, `compat.py`):**
  - Picking an audio file (`.mp3`, `.wav`, `.ogg`, `.flac`) with **Auto-Setup in Sequencer** enabled immediately creates the Video Sequencer if missing, places `BeatSync_Audio` on an unoccupied channel, enables waveform display & RAM caching, unmutes playback audio, turns on scrubbing + `AUDIO_SYNC`, matches the scene End Frame to the track length, and enables FFmpeg `AAC` audio export if needed.
  - Includes 1-click **Setup in Sequencer**, **Match Timeline to Audio**, **Remove Sequencer Audio**, live **Volume** & **Mute** controls, and configurable channel/start-frame options.
- **Multi-Band Audio Analyzer (`audio_engine.py`):**
  - Supports `.mp3`, `.wav`, `.ogg`, and `.flac` tracks.
  - Bakes 4 isolated frequency bands onto a clean hidden `BeatSync_Controller` empty inside a `BeatSync` collection:
    - **Sub-Bass** (`20 – 120 Hz`)
    - **Kick** (`120 – 250 Hz`)
    - **Mids / Vocals** (`250 – 2500 Hz`)
    - **Highs / Hi-Hats** (`4000 – 16000 Hz`)
  - Automatically peak-normalizes every band into `0.0 – 1.0`, provides reversible live **Smoothing**, and syncs audio to the **Video Sequencer** for viewport playback.
- **Universal Property Reactor — Drive *Any* Property in Blender (`reactor_engine.py`):**
  - **Right-Click Anywhere:** Right-click *any* numeric slider, vector, color, or toggle anywhere in Blender (**Modifiers**, **Geometry Nodes inputs**, **Shape Keys**, **Material Shader nodes** like Roughness/Metallic/Bump/Noise, **Camera Lens & DOF**, **Light Color/Spot/Radius**, **Constraints**, **World Shaders**, **Compositor Nodes**, or **Custom Properties**) → **BeatSync → Link to Sub-Bass / Kick / Mids / Highs** (or **Unlink from BeatSync**).
  - **Link Any Property... Search Picker:** Search and link any discovered property directly from the BeatSync sidebar panel.
  - **Link by Data Path:** Paste any Blender RNA data path with target scope (`Object`, `Object Data`, `Active Material`, `Shape Keys`, `World Shader`, `Compositor`, `Scene`).
  - **Per-Link Live Tuning:** Every linked property gets independent `Band`, `Base`, `Threshold (Gate)`, `Sensitivity`, `Min`, `Max Boost`, and `Invert Direction` controls with clean baseline restoration on unlink.
- **1-Click Quick Reactor Linkers (`reactor_engine.py`):**
  - **Scale Pulse** (Uniform XYZ or single axis `X`/`Y`/`Z`)
  - **Location Bounce** (Z-height hop or X/Y/Z bounce)
  - **Rotation Kick** (radians punch on chosen axis)
  - **Light Flash** (drives `Light.energy`)
  - **Emission Pulse** (drives `Principled BSDF` `Emission Strength` or `Emission` shader `Strength`)
  - All drivers use fast pure-C Simple Expressions (`base ± min(max((band - thr) * sens, mn), mx)`) with zero slow-Python warnings.
- **1-Click Quick Presets (`presets.py`):**
  - **Sub-Bass Woofer Pump**
  - **Club Strobe Light**
  - **Neon Emission Flicker**
  - **Camera Bass Impact** (Z-bounce + FOV lens micro-punch)
- **Live Band Monitor & Artist N-Panel (`ui.py`):**
  - Clean **3D Viewport Sidebar (`N`) → BeatSync** panel with real-time `0.00–1.00` VU meters during playback/scrubbing, active object & universal property live tuning, Quick Presets, and **Reset / Clear All BeatSync**.
- **Blender 4.2 – 5.0+ Compatibility (`compat.py`):**
  - Handles both `action.fcurves` (4.2–4.3) and Slotted Actions / channelbags (4.4–5.0+).
  - Handles both `sequence_editor.sequences` (4.2–4.3) and `sequence_editor.strips` (4.4–5.0+).
  - Handles both `scene.node_tree` (4.2–4.5) and `scene.compositing_node_group` (5.0+).
  - Handles both Blender 4.2–4.3 and 4.4–5.0+ `context.property` right-click resolution.

## Installation

1. Download `beatsync_reactor-1.2.0.zip` from [`dist/`](dist/beatsync_reactor-1.2.0.zip) or the **Releases** page.
2. Open Blender **4.2 – 5.0+**.
3. Go to **Edit → Preferences → Get Extensions → Install from Disk...** (top-right dropdown arrow).
4. Select `beatsync_reactor-1.2.0.zip`.
5. Open the **3D Viewport Sidebar (`N`) → BeatSync**.

## License

GPL-3.0-or-later
