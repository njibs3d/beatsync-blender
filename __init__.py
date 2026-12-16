"""BeatSync — 1-Click Audio-to-Keyframe & Beat Reactor for Blender 4.2 - 5.0+."""

from . import audio_engine, compat, presets, properties, reactor_engine, ui


_MODULES = (
    properties,
    audio_engine,
    reactor_engine,
    presets,
    ui,
)


def register() -> None:
    """Register all BeatSync PropertyGroups, operators, handlers, and UI panels."""
    for module in _MODULES:
        module.register()


def unregister() -> None:
    """Unregister all BeatSync UI panels, handlers, operators, and PropertyGroups."""
    for module in reversed(_MODULES):
        module.unregister()


if __name__ == "__main__":
    register()
