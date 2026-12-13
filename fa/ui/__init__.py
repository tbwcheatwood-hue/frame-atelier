"""Modular PySide6 components for the Frame Atelier studio."""

from .canvas import CanvasView, Graph, MaskPad, Timeline
from .gen_panel import GenPanel
from .inspector import Inspector, ScrubSpinBox
from .layers_panel import LayersPanel
from .llm_panel import LLMPanel
from .repo_panel import RepoPanel
from .toolbar import Toolbar

__all__ = [
    "CanvasView", "Graph", "MaskPad", "Timeline", "GenPanel", "Inspector",
    "ScrubSpinBox", "LayersPanel", "LLMPanel", "RepoPanel", "Toolbar",
]
