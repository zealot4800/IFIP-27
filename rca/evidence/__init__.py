"""Evidence compiler: raw telemetry in, compact layer-tagged records out."""
from .compiler import compile_incident
from .detection import describe, opening_record

__all__ = ["compile_incident", "describe", "opening_record"]
