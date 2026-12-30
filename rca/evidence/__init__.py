"""Evidence compiler: raw telemetry in, compact layer-tagged records out."""
from .cache import compiled_for
from .compiler import compile_incident
from .detection import THRESHOLD, describe, opening_record

__all__ = ["THRESHOLD", "compile_incident", "compiled_for", "describe", "opening_record"]
