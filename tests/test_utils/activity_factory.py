"""Factory for voice activity as a provider would report it."""

from typing import Sequence, Tuple

import numpy as np

from utils.result_types import VocalActivity

HOP_MS = 20.0


def build_activity(
    phrases_ms: Sequence[Tuple[float, float]], start_ms: float = 0.0, end_ms: float = 60000.0
) -> VocalActivity:
    """
    Create voice activity from audible phrases.

    Args:
        phrases_ms: (start_ms, end_ms) of each phrase in the source audio
        start_ms: Start of the analyzed region
        end_ms: End of the analyzed region
    """
    times = np.arange(start_ms, end_ms, HOP_MS)
    active = np.zeros(len(times), dtype=bool)
    for phrase_start, phrase_end in phrases_ms:
        active |= (times >= phrase_start) & (times < phrase_end)
    onsets = [start for start, _ in phrases_ms if start_ms <= start < end_ms]
    return VocalActivity(start_ms, HOP_MS, active, onsets)
