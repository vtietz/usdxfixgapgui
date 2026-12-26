"""
Vocal activity detection for the MDX provider.

Turns the energy envelope of a separated vocal stem into voice activity and onset candidates using:
- Short-time RMS energy
- Noise floor estimation that tolerates vocals in the initial window
- Combined SNR and absolute thresholds
"""

import logging
from typing import List, Tuple

import numpy as np

from utils.providers.mdx.config import MdxConfig
from utils.result_types import VocalActivity

logger = logging.getLogger(__name__)

# Share of frames assumed to be free of vocals when the initial window is not
QUIET_FRAME_SHARE = 0.2
# Initial window counts as "already singing" when it is this much louder than the quiet frames
EARLY_ACTIVITY_RATIO = 2.0
# The threshold may not exceed this share of the loud level, otherwise a noisy stem hides real vocals
MAX_THRESHOLD_SHARE = 0.35
# Vocals must pause this long before a restart counts as a new onset
MIN_SILENCE_MS = 150.0


def compute_rms(audio: np.ndarray, frame_samples: int, hop_samples: float) -> np.ndarray:
    """
    Compute short-time RMS energy.

    Args:
        audio: Audio signal (mono)
        frame_samples: Frame size in samples
        hop_samples: Hop size in samples, may be fractional so frame times never drift

    Returns:
        Array of RMS values for each frame
    """
    if len(audio) < frame_samples:
        return np.array([])

    num_frames = 1 + int((len(audio) - frame_samples) / hop_samples)
    starts = np.round(np.arange(num_frames) * hop_samples).astype(int)
    starts = starts[starts + frame_samples <= len(audio)]
    energy = np.concatenate(([0.0], np.cumsum(np.square(audio, dtype=np.float64))))
    mean_energy = (energy[starts + frame_samples] - energy[starts]) / frame_samples
    return np.sqrt(np.maximum(mean_energy, 0.0))


def estimate_noise_floor(rms_values: np.ndarray, noise_floor_frames: int) -> Tuple[float, float]:
    """
    Estimate noise floor and standard deviation.

    Uses the initial frames. If those are much louder than the quietest part of the region, vocals are
    already active there and the quietest frames are used instead.

    Args:
        rms_values: Array of RMS values
        noise_floor_frames: Number of initial frames to use for estimation

    Returns:
        Tuple of (noise_floor, sigma)
    """
    if len(rms_values) == 0:
        return (0.0, 0.0)

    initial = rms_values[: max(1, noise_floor_frames)]
    quiet = rms_values[rms_values <= np.quantile(rms_values, QUIET_FRAME_SHARE)]

    noise_frames = initial
    if np.median(initial) > EARLY_ACTIVITY_RATIO * np.median(quiet):
        noise_frames = quiet
    return (float(np.median(noise_frames)), float(np.std(noise_frames)))


def compute_threshold(rms_values: np.ndarray, config: MdxConfig) -> float:
    """Return the RMS level above which a frame counts as vocal activity."""
    noise_floor_frames = int(config.noise_floor_duration_ms / config.hop_duration_ms)
    noise_floor, noise_sigma = estimate_noise_floor(rms_values, noise_floor_frames)
    snr_threshold = noise_floor + config.onset_snr_threshold * noise_sigma
    loud_limit = MAX_THRESHOLD_SHARE * float(np.quantile(rms_values, 0.95))
    return max(min(snr_threshold, loud_limit), config.onset_abs_threshold)


def find_active_runs(active: np.ndarray) -> List[Tuple[int, int]]:
    """Return (start, end) frame indices of consecutive active frames, end exclusive."""
    edges = np.diff(np.concatenate(([0], active.astype(np.int8), [0])))
    return list(zip(np.flatnonzero(edges == 1).tolist(), np.flatnonzero(edges == -1).tolist()))


def detect_vocal_activity(rms_values: np.ndarray, start_ms: float, config: MdxConfig) -> VocalActivity:
    """
    Detect voice activity and onset candidates in the RMS envelope of a vocal stem.

    An onset is sustained activity after a pause. Activity in the very first frame is an onset only at the
    start of the audio. Elsewhere the vocals may have begun before the analyzed region.

    Args:
        rms_values: RMS envelope with config.hop_duration_ms spacing
        start_ms: Source-relative position of the first frame
        config: MDX configuration with detection parameters

    Returns:
        Voice activity with source-relative onset candidates
    """
    hop_ms = config.hop_duration_ms
    if len(rms_values) == 0:
        return VocalActivity(start_ms, hop_ms, np.zeros(0, dtype=bool))

    threshold = compute_threshold(rms_values, config)
    active = rms_values > threshold

    onsets: List[float] = []
    previous_end = None
    for run_start, run_end in find_active_runs(active):
        if (run_end - run_start) * hop_ms < config.min_voiced_duration_ms:
            continue
        if previous_end is None:
            is_onset = run_start > 0 or start_ms <= 0
        else:
            is_onset = (run_start - previous_end) * hop_ms >= MIN_SILENCE_MS
        if is_onset:
            onsets.append(start_ms + run_start * hop_ms)
        previous_end = run_end

    logger.debug("Vocal activity from %.0fms: threshold=%.4f, %d onset candidates", start_ms, threshold, len(onsets))
    return VocalActivity(start_ms, hop_ms, active, onsets)
