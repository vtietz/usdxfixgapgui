"""
Region scanner for the MDX provider.

Separates vocals section by section and keeps their energy envelope, so a growing search region only separates
audio it has not seen yet. Onsets are detected on the joined envelope, which avoids section boundary effects.
"""

import logging
import math
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
import torch
import torchaudio

from utils.providers.exceptions import DetectionFailedError
from utils.providers.mdx.audio_compat import get_audio_info_compat, load_audio_compat
from utils.providers.mdx.config import MdxConfig
from utils.providers.mdx.detection import compute_rms, detect_vocal_activity
from utils.providers.mdx.vocals_cache import VocalsCache
from utils.result_types import VocalActivity

logger = logging.getLogger(__name__)

# Extra audio around each section, so separation has context at the edges and the last frame is complete
SECTION_CONTEXT_MS = 1000.0

SeparateVocals = Callable[[torch.Tensor, int, Optional[Callable[[], bool]]], np.ndarray]


class VocalScanner:
    """Provides voice activity for any region of one audio file."""

    def __init__(self, audio_file: str, config: MdxConfig, separate_vocals: SeparateVocals, vocals_cache: VocalsCache):
        """
        Args:
            audio_file: Path to audio file
            config: MDX configuration
            separate_vocals: Function(waveform, sample_rate, check_cancellation) returning the vocal stem
            vocals_cache: Receives separated sections for reuse in the confidence computation
        """
        self._audio_file = audio_file
        self._config = config
        self._separate_vocals = separate_vocals
        self._vocals_cache = vocals_cache
        self._sections: Dict[int, np.ndarray] = {}

        info = get_audio_info_compat(audio_file)
        self._sample_rate = info.sample_rate
        self._duration_ms = info.num_frames / info.sample_rate * 1000.0

        # Sections hold whole frames so joined envelopes stay on one time grid
        self._section_frames = max(1, round(config.chunk_duration_ms / config.hop_duration_ms))
        self._section_ms = self._section_frames * config.hop_duration_ms

    def scan(
        self, start_ms: float, end_ms: float, check_cancellation: Optional[Callable[[], bool]] = None
    ) -> VocalActivity:
        """
        Return voice activity for the region, widened to whole sections and clamped to the audio.

        Raises:
            DetectionFailedError: If cancelled
        """
        first = int(max(0.0, start_ms) // self._section_ms)
        end = math.ceil(min(end_ms, self._duration_ms) / self._section_ms)
        for missing_first, missing_end in self._missing_spans(first, end):
            self._load_sections(missing_first, missing_end, check_cancellation)

        rms_values = np.concatenate([self._sections[i] for i in range(first, end)]) if end > first else np.array([])
        return detect_vocal_activity(rms_values, first * self._section_ms, self._config)

    def _missing_spans(self, first: int, end: int) -> List[Tuple[int, int]]:
        """Group sections not scanned yet into consecutive (first, end) spans."""
        spans: List[Tuple[int, int]] = []
        for index in range(first, end):
            if index in self._sections:
                continue
            if spans and spans[-1][1] == index:
                spans[-1] = (spans[-1][0], index + 1)
            else:
                spans.append((index, index + 1))
        return spans

    def _load_sections(self, first: int, end: int, check_cancellation: Optional[Callable[[], bool]]) -> None:
        """Decode a span once, then separate it section by section."""
        span_start_ms = max(0.0, first * self._section_ms - SECTION_CONTEXT_MS)
        span_end_ms = min(self._duration_ms, end * self._section_ms + SECTION_CONTEXT_MS)
        frame_offset = round(span_start_ms * self._sample_rate / 1000.0)
        num_frames = round((span_end_ms - span_start_ms) * self._sample_rate / 1000.0)

        with load_audio_compat(self._audio_file, frame_offset=frame_offset, num_frames=num_frames) as (
            waveform,
            sample_rate,
        ):
            if waveform.shape[0] == 1:
                waveform = waveform.repeat(2, 1)
            if self._config.resample_hz > 0 and sample_rate != self._config.resample_hz:
                waveform = torchaudio.functional.resample(waveform, sample_rate, self._config.resample_hz)
                sample_rate = self._config.resample_hz

            for index in range(first, end):
                if check_cancellation and check_cancellation():
                    raise DetectionFailedError("Search cancelled by user", provider_name="mdx")
                self._sections[index] = self._scan_section(
                    index, waveform, sample_rate, span_start_ms, check_cancellation
                )

    def _scan_section(
        self,
        index: int,
        waveform: torch.Tensor,
        sample_rate: int,
        span_start_ms: float,
        check_cancellation: Optional[Callable[[], bool]],
    ) -> np.ndarray:
        """Separate one section and return its RMS envelope without the surrounding context."""
        section_start_ms = index * self._section_ms
        chunk_start_ms = max(span_start_ms, section_start_ms - SECTION_CONTEXT_MS)
        chunk_end_ms = section_start_ms + self._section_ms + SECTION_CONTEXT_MS

        first_sample = round((chunk_start_ms - span_start_ms) * sample_rate / 1000.0)
        end_sample = round((chunk_end_ms - span_start_ms) * sample_rate / 1000.0)
        chunk = waveform[:, first_sample:end_sample]
        if chunk.shape[1] == 0:
            return np.array([])

        logger.debug("Separating section at %.1fs", section_start_ms / 1000.0)
        vocals = self._separate_vocals(chunk, sample_rate, check_cancellation)
        actual_end_ms = chunk_start_ms + chunk.shape[1] / sample_rate * 1000.0
        self._vocals_cache.put(self._audio_file, chunk_start_ms, actual_end_ms, vocals)

        mono = np.mean(vocals, axis=0) if vocals.ndim > 1 else vocals
        context_samples = round((section_start_ms - chunk_start_ms) * sample_rate / 1000.0)
        frame_samples = int(self._config.frame_duration_ms * sample_rate / 1000.0)
        hop_samples = self._config.hop_duration_ms * sample_rate / 1000.0
        return compute_rms(mono[context_samples:], frame_samples, hop_samples)[: self._section_frames]
