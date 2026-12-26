from typing import List, Tuple, Optional
from PySide6.QtCore import Signal
from common.config import Config
from model.gap_info import GapInfoStatus
from model.usdx_file import Note
from services.usdx_file_service import USDXFileService
from managers.worker_queue_manager import IWorker, IWorkerSignals
import utils.audio as audio
import utils.detect_gap as detect_gap
from utils.detect_gap import DetectGapOptions
from utils.gap_detection.alignment import ChartTiming
from utils.result_types import DetectionOutcome

import logging

logger = logging.getLogger(__name__)


class DetectGapWorkerOptions:
    """Options for the DetectGapWorker."""

    def __init__(
        self,
        audio_file: str,
        txt_file: str,
        notes: Optional[List[Note]],  # None if not loaded yet, e.g. for cached songs
        bpm,
        original_gap: int,
        duration_ms: int,
        config: Config,
        tmp_path: str,
        overwrite=False,
    ):
        self.audio_file = audio_file
        self.txt_file = txt_file
        self.notes = notes
        self.original_gap = original_gap
        self.duration_ms = duration_ms
        self.config = config
        self.tmp_path = tmp_path
        self.overwrite = overwrite
        self.bpm = bpm


class GapDetectionResult:
    """Class to hold gap detection results separate from the Song object."""

    def __init__(self, song_file_path: str):
        # Reference to identify which song this relates to
        self.song_file_path = song_file_path

        # Detection results. The outcome stays None if detection was cancelled or failed.
        self.outcome: Optional[DetectionOutcome] = None
        self.reason: Optional[str] = None
        self.detected_gap: Optional[int] = None
        self.original_gap: Optional[int] = None
        self.silence_periods: Optional[List[Tuple[float, float]]] = None
        self.gap_diff: Optional[int] = None
        self.duration_ms: Optional[float] = None
        self.status: Optional[GapInfoStatus] = None
        self.error: Optional[str] = None

        # Extended detection metadata
        self.confidence: Optional[float] = None
        self.alignment_confidence: Optional[float] = None
        self.detection_method: str = "unknown"
        self.preview_wav_path: Optional[str] = None
        self.waveform_json_path: Optional[str] = None
        self.detected_gap_ms: Optional[float] = None


class WorkerSignals(IWorkerSignals):
    finished = Signal(GapDetectionResult)


class DetectGapWorker(IWorker):
    def __init__(self, options: DetectGapWorkerOptions):
        super().__init__(is_instant=True)
        self.signals = WorkerSignals()
        self.options = options
        self._isCancelled = False
        self.description = f"Detecting gap in {options.audio_file}."

    async def run(self):
        result = GapDetectionResult(self.options.txt_file)
        result.original_gap = self.options.original_gap

        try:
            logger.debug(f"Detecting gap for '{self.options.audio_file}'...")

            notes = self.options.notes
            if notes is None:
                notes = (await USDXFileService.create_and_load(self.options.txt_file)).notes

            # Create detect gap options with config
            detect_options = DetectGapOptions(
                audio_file=self.options.audio_file,
                tmp_root=self.options.tmp_path,
                original_gap=self.options.original_gap,
                audio_length=self.options.duration_ms,
                default_detection_time=self.options.config.default_detection_time,
                silence_detect_params="silencedetect=noise=-10dB:d=0.2",  # Default value
                overwrite=self.options.overwrite,
                config=self.options.config,  # Pass config for provider selection
                chart=ChartTiming.from_notes(notes, self.options.bpm),
            )

            # Perform gap detection
            detection_result = detect_gap.perform(detect_options, self.is_cancelled)

            # A GAP proposal exists only if the vocals support one, otherwise the song needs review
            detected_gap = detection_result.detected_gap
            if detected_gap is None:
                result.status = GapInfoStatus.REVIEW
            else:
                result.gap_diff = abs(self.options.original_gap - detected_gap)
                is_match = result.gap_diff <= self.options.config.gap_tolerance
                result.status = GapInfoStatus.MATCH if is_match else GapInfoStatus.MISMATCH

            # Populate the result with basic fields
            result.outcome = detection_result.outcome
            result.reason = detection_result.reason
            result.detected_gap = detected_gap
            result.silence_periods = detection_result.silence_periods

            # Populate extended detection metadata
            result.confidence = detection_result.confidence
            result.alignment_confidence = detection_result.alignment_confidence
            result.detection_method = detection_result.detection_method
            result.preview_wav_path = detection_result.preview_wav_path
            result.waveform_json_path = detection_result.waveform_json_path
            result.detected_gap_ms = detection_result.detected_gap_ms

            # Set duration if available
            if self.options.duration_ms:
                result.duration_ms = self.options.duration_ms
            else:
                result.duration_ms = audio.get_audio_duration(self.options.audio_file, self.is_cancelled)

            logger.debug(f"Emitting finished signal for gap detection: {self.options.txt_file}")
            self.signals.finished.emit(result)
            logger.debug(f"Finished signal emitted successfully for: {self.options.txt_file}")

        except Exception as e:
            # Check if this is a user cancellation (not a real error)
            error_msg = str(e).lower()
            is_cancellation = "cancelled by user" in error_msg or "canceled by user" in error_msg

            if is_cancellation:
                logger.info(f"Gap detection cancelled for '{self.options.audio_file}'")
                # For cancellations, keep the previous status (don't mark as ERROR)
                # Result status remains as it was initialized (NOT_PROCESSED or previous state)
            else:
                logger.exception(f"Error detecting gap for '{self.options.audio_file}'")
                result.error = str(e)
                result.status = GapInfoStatus.ERROR  # Only set ERROR for real errors
                self.signals.error.emit(e)

            # We should still emit the result
            self.signals.finished.emit(result)
