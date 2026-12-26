"""
Demucs-based vocal separation provider with energy-based voice activity detection.

Process:
    1. Separate the requested region section by section with Demucs
    2. Join the energy envelopes of the vocal stem on one source-relative time grid
    3. Detect voice activity and onset candidates against an adaptive threshold

The provider reports what is audible. Deciding which GAP fits the chart is up to utils.gap_detection.alignment.
"""

import logging
import os
import warnings
import numpy as np
from typing import Optional, Callable
import torch
import torchaudio

from demucs.apply import apply_model
from utils.providers.base import IDetectionProvider
from utils.providers.exceptions import DetectionFailedError
from utils.providers.mdx.config import MdxConfig
from utils.providers.mdx.model_loader import ModelLoader
from utils.providers.mdx.logging import flush_logs as _flush_logs
from utils.providers.mdx.separator import separate_vocals_chunk
from utils.providers.mdx.confidence import compute_confidence_score
from utils.providers.mdx.vocals_cache import VocalsCache
from utils.providers.mdx.vocal_scanner import VocalScanner
from utils.providers.mdx.audio_compat import load_audio_compat
from utils.result_types import VocalActivity

# Suppress TorchAudio MP3 warning globally for this module
warnings.filterwarnings("ignore", message=".*MPEG_LAYER_III.*")
warnings.filterwarnings("ignore", category=UserWarning, module="torchaudio")

logger = logging.getLogger(__name__)


class MdxProvider(IDetectionProvider):
    """
    Demucs-based provider with incremental region scanning and energy-based voice activity.

    Separation removes the instruments, so an energy threshold on the vocal stem is a usable activity signal.
    """

    def __init__(self, config):
        """Initialize MDX provider with configuration."""
        super().__init__(config)

        # Parse and validate configuration
        self.mdx_config = MdxConfig.from_config(config)

        # Model loader (lazy loading)
        self._model_loader = ModelLoader()
        self._device = self._model_loader.get_device()

        # LRU cache for separated vocals (avoid re-separation in compute_confidence)
        self._vocals_cache = VocalsCache()

        # Scanner of the audio file analyzed last
        self._scanner: Optional[VocalScanner] = None
        self._scanner_file: Optional[str] = None

        logger.debug(
            "MDX provider initialized: chunk=%sms, SNR_threshold=%s, abs_threshold=%s, device=%s, fp16=%s",
            self.mdx_config.chunk_duration_ms,
            self.mdx_config.onset_snr_threshold,
            self.mdx_config.onset_abs_threshold,
            self._device,
            (self.mdx_config.use_fp16 and self._device == "cuda"),
        )

    def _get_demucs_model(self):
        """
        Get Demucs model (lazy loading via ModelLoader).

        Returns cached model or loads new one with optimizations.
        Thread-safe via ModelLoader's internal lock.
        """
        return self._model_loader.get_model(self._device, self.mdx_config.use_fp16)

    @staticmethod
    def _raise_if_cancelled(check_cancellation: Optional[Callable[[], bool]]) -> None:
        if check_cancellation and check_cancellation():
            raise DetectionFailedError("Separation cancelled by user", provider_name="mdx")

    @staticmethod
    def _ensure_stereo(waveform: "torch.Tensor") -> "torch.Tensor":
        if waveform.shape[0] == 1:
            return waveform.repeat(2, 1)
        return waveform

    def _cap_waveform_duration(
        self, waveform: "torch.Tensor", sample_rate: int, duration: int
    ) -> tuple["torch.Tensor", float]:
        track_duration_sec = waveform.shape[1] / sample_rate
        if duration > 0 and duration < track_duration_sec:
            num_samples = int(duration * sample_rate)
            waveform = waveform[:, :num_samples]
            logger.debug("Capping preview vocals to first %ss (track is %.1fs)", duration, track_duration_sec)
        else:
            logger.debug("Separating full track (%.1fs)", track_duration_sec)
        return waveform, track_duration_sec

    def _run_demucs_separation(
        self,
        waveform: "torch.Tensor",
        sample_rate: int,
        duration: int,
        track_duration_sec: float,
    ) -> "torch.Tensor":
        separation_desc = f"{duration}s preview" if duration > 0 and duration < track_duration_sec else "full-track"
        logger.debug("Running %s Demucs separation (this may take a while)...", separation_desc)
        model = self._get_demucs_model()

        import time

        start_time = time.time()
        with torch.no_grad():
            waveform = waveform.to(self._device)
            use_autocast = self._device == "cuda" and self.mdx_config.use_fp16
            with torch.amp.autocast("cuda", enabled=use_autocast, dtype=torch.float16):
                sources = apply_model(model, waveform.unsqueeze(0), device=self._device)
            vocals = sources[0, 3].cpu()

        elapsed = time.time() - start_time
        logger.debug("Separation complete in %.1fs", elapsed)
        return vocals

    @staticmethod
    def _save_vocals_file(destination_vocals_filepath: str, vocals: "torch.Tensor", sample_rate: int) -> None:
        logger.debug("Saving vocals to: %s", destination_vocals_filepath)
        os.makedirs(os.path.dirname(destination_vocals_filepath), exist_ok=True)

        if destination_vocals_filepath.endswith(".mp3"):
            temp_wav = destination_vocals_filepath.replace(".mp3", "_temp.wav")
            torchaudio.save(temp_wav, vocals, sample_rate)

            import subprocess

            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                temp_wav,
                "-b:a",
                "320k",
                "-write_xing",
                "0",
                destination_vocals_filepath,
            ]
            result = subprocess.run(cmd, capture_output=True)

            if result.returncode != 0:
                logger.error("FFmpeg conversion failed: %s", result.stderr.decode("utf-8", errors="ignore"))
                raise RuntimeError(f"FFmpeg MP3 conversion failed with exit code {result.returncode}")

            if os.path.exists(temp_wav):
                os.remove(temp_wav)
        else:
            torchaudio.save(destination_vocals_filepath, vocals, sample_rate)

    def get_vocals_file(
        self,
        audio_file: str,
        temp_root: str,
        destination_vocals_filepath: str,
        duration: int = 60,
        overwrite: bool = False,
        check_cancellation: Optional[Callable[[], bool]] = None,
    ) -> str:
        """
        Prepare vocals using Demucs separation.

        For preview/final vocals, this creates a full-quality separated vocal file.
        Uses Demucs 'htdemucs' model for high-quality separation.

        Args:
            audio_file: Absolute path to input audio
            temp_root: Root directory for temporary files
            destination_vocals_filepath: Target path for vocals file
            duration: Track duration in seconds (not used - separates full track)
            overwrite: If True, regenerate even if destination exists
            check_cancellation: Callback returning True if user cancelled

        Returns:
            Absolute path to vocals file

        Raises:
            DetectionFailedError: If Demucs separation fails
        """
        logger.debug("Preparing vocals from %s", audio_file)

        if not os.path.exists(destination_vocals_filepath) or overwrite:
            try:
                self._raise_if_cancelled(check_cancellation)

                # Load audio (handles M4A conversion automatically)
                logger.debug("Loading audio file...")
                with load_audio_compat(audio_file) as (waveform, sample_rate):
                    waveform = self._ensure_stereo(waveform)
                    waveform, track_duration_sec = self._cap_waveform_duration(waveform, sample_rate, duration)
                    self._raise_if_cancelled(check_cancellation)

                    vocals = self._run_demucs_separation(waveform, sample_rate, duration, track_duration_sec)
                    self._raise_if_cancelled(check_cancellation)

                    self._save_vocals_file(destination_vocals_filepath, vocals, sample_rate)
                    logger.debug("Vocals prepared successfully at %s", destination_vocals_filepath)

            except Exception as e:
                if "cancelled" in str(e).lower():
                    raise
                raise DetectionFailedError(f"Demucs vocals preparation failed: {e}", provider_name="mdx", cause=e)
        else:
            logger.debug("Using existing vocals at %s", destination_vocals_filepath)

        return destination_vocals_filepath

    def detect_vocal_activity(
        self,
        audio_file: str,
        start_ms: float,
        end_ms: float,
        check_cancellation: Optional[Callable[[], bool]] = None,
    ) -> VocalActivity:
        """
        Separate vocals in the region and detect voice activity on the stem.

        The scanner of the current audio file is kept, so growing regions only separate new audio.

        Raises:
            DetectionFailedError: If scanning fails or is cancelled
        """
        try:
            if self._scanner is None or self._scanner_file != audio_file:
                self._scanner = VocalScanner(
                    audio_file, self.mdx_config, self._separate_vocals_chunk, self._vocals_cache
                )
                self._scanner_file = audio_file

            logger.info(
                "Scanning vocals from %.1fs to %.1fs on %s",
                max(0.0, start_ms) / 1000,
                end_ms / 1000,
                "GPU (CUDA)" if self._device == "cuda" else "CPU",
            )
            _flush_logs()
            return self._scanner.scan(start_ms, end_ms, check_cancellation)
        except Exception as e:
            if "cancelled" in str(e).lower():
                raise
            raise DetectionFailedError(f"MDX vocal scan failed: {e}", provider_name="mdx", cause=e)

    def compute_confidence(
        self, audio_file: str, detected_gap_ms: float, check_cancellation: Optional[Callable[[], bool]] = None
    ) -> float:
        """
        Compute confidence based on SNR (Signal-to-Noise Ratio) at onset.

        Delegates to confidence module which uses cached vocals when available.

        Args:
            audio_file: Original audio file
            detected_gap_ms: Detected gap position in milliseconds
            check_cancellation: Callback returning True if user cancelled

        Returns:
            Confidence score in range [0.0, 1.0]
        """
        return compute_confidence_score(
            audio_file=audio_file,
            detected_gap_ms=detected_gap_ms,
            vocals_cache=self._vocals_cache.cache_dict,
            separate_vocals_fn=self._separate_vocals_chunk,
            check_cancellation=check_cancellation,
        )

    def get_method_name(self) -> str:
        """Return provider identifier."""
        return "mdx"

    # ============================================================================
    # Private helper methods
    # ============================================================================

    def _separate_vocals_chunk(
        self, waveform: "torch.Tensor", sample_rate: int, check_cancellation: Optional[Callable[[], bool]] = None
    ) -> np.ndarray:
        """
        Separate vocals from audio chunk using Demucs (delegates to separator module).

        Args:
            waveform: Audio waveform tensor (channels, samples)
            sample_rate: Sample rate of audio
            check_cancellation: Cancellation callback

        Returns:
            Vocals-only numpy array (channels, samples)
        """
        model = self._get_demucs_model()
        return separate_vocals_chunk(
            model=model,
            waveform=waveform,
            sample_rate=sample_rate,
            device=self._device,
            use_fp16=self.mdx_config.use_fp16,
            check_cancellation=check_cancellation,
        )
