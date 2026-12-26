"""Gap detection pipeline module.

Provides modular gap detection implementation
with clear separation of concerns and testable components.
"""

from .pipeline import (
    GapDetectionContext,
    validate_inputs,
    calculate_detection_time,
    normalize_context,
    find_alignment,
    perform,
)

__all__ = [
    "GapDetectionContext",
    "validate_inputs",
    "calculate_detection_time",
    "normalize_context",
    "find_alignment",
    "perform",
]
