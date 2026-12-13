"""Modular PySide6 components for the Frame Atelier studio."""

from .canvas import CanvasView, MaskPad, Timeline
from .gen_panel import GenPanel
from .inspector import Inspector, ScrubSpinBox
from .layers_panel import LayersPanel
from .llm_panel import LLMPanel
from .repo_panel import RepoPanel
from .settings_dialog import SettingsDialog
from .toolbar import Toolbar

__all__ = [
    "CanvasView", "MaskPad", "Timeline", "GenPanel", "Inspector",
    "ScrubSpinBox", "LayersPanel", "LLMPanel", "RepoPanel", "SettingsDialog",
    "Toolbar",
]
