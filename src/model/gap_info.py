from datetime import datetime
from enum import Enum
import logging
from typing import List, Tuple, Optional

from utils.result_types import DetectionOutcome

logger = logging.getLogger(__name__)


class GapInfoStatus(Enum):
    NOT_PROCESSED = "NOT_PROCESSED"
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    REVIEW = "REVIEW"
    SOLVED = "SOLVED"
    UPDATED = "UPDATED"
    ERROR = "ERROR"


class GapInfo:
    """Data class for song gap analysis information"""

    def __init__(self, file_path: str = "", txt_basename: str = ""):
        # File path where the gap info will be stored
        self.file_path = file_path

        # Txt basename for multi-entry support (e.g., "SongA.txt")
        self.txt_basename = txt_basename

        # Status and gap information
        self._status = GapInfoStatus.NOT_PROCESSED
        self.original_gap = 0
        self.detected_gap: Optional[int] = None  # None without a supported detection, 0 is a real result
        self.updated_gap = 0
        self.diff: Optional[int] = None

        # Audio information
        self.duration = 0

        # Metadata
        self.processed_time = ""
        self.silence_periods: List[Tuple[float, float]] = []

        # Normalization data
        self.is_normalized = False
        self.normalized_date: Optional[str] = None
        self.normalization_level: Optional[float] = None

        # Detection method and metadata (new fields)
        self.detection_method: str = "mdx"  # Default to MDX (only supported method)
        self.preview_wav_path: Optional[str] = None
        self.waveform_json_path: Optional[str] = None
        self.confidence: Optional[float] = None  # Onset strength 0.0-1.0
        self.alignment_confidence: Optional[float] = None  # Agreement of chart and vocals 0.0-1.0

        # Evidence behind the detection. None if not processed or saved before outcomes existed.
        self.detection_outcome: Optional[DetectionOutcome] = None
        self.outcome_reason: Optional[str] = None

        # Detection markers
        self.detected_gap_ms: Optional[float] = None
        self.first_note_ms: Optional[float] = None
        self.tolerance_band_ms: Optional[int] = None

        # Processed file signatures (persist last processed txt/audio state)
        self.processed_txt_signature = None
        self.processed_audio_signature = None

        # Error information
        self.error_message: Optional[str] = None

        # Reference to owner song
        self.owner = None

    @property
    def status(self):
        return self._status

    @status.setter
    def status(self, value):
        # Ensure status is always stored as enum, even if string is passed
        if isinstance(value, str):
            try:
                value = GapInfoStatus[value]
            except KeyError:
                logger.warning(f"Invalid status string '{value}', defaulting to ERROR")
                value = GapInfoStatus.ERROR
        elif not isinstance(value, GapInfoStatus):
            logger.warning(f"Invalid status type {type(value)}, defaulting to ERROR")
            value = GapInfoStatus.ERROR

        self._status = value
        # Update owner's status when this status changes
        if hasattr(self, "owner") and self.owner is not None:
            self.owner._gap_info_updated()

    def discard_ambiguous_legacy_detection(self) -> None:
        """
        Drop a detection saved before outcomes existed if its zero may stand for a missed onset.

        MATCH and MISMATCH came from that detection, so the song has to be detected again. SOLVED and
        UPDATED were decided by the user and stay.
        """
        raw_onset = self.detected_gap if self.detected_gap_ms is None else self.detected_gap_ms
        if self.detection_outcome is not None or raw_onset != 0:
            return

        self.detected_gap = None
        self.detected_gap_ms = None
        self.diff = None
        if self._status in (GapInfoStatus.MATCH, GapInfoStatus.MISMATCH):
            self.status = GapInfoStatus.NOT_PROCESSED

    def __setstate__(self, state):
        """Restore from the song cache, including entries written before newer fields existed."""
        self.__dict__.update(GapInfo().__dict__)
        self.__dict__.update(state)
        # The owning song is still being restored and picks up the status itself
        owner, self.owner = self.owner, None
        self.discard_ambiguous_legacy_detection()
        self.owner = owner

    def set_normalized(self):
        """Mark the audio as normalized with current timestamp"""
        self.is_normalized = True
        self.normalized_date = datetime.now().isoformat()

    async def save(self, refresh_timestamp: bool = True):
        """For backward compatibility - delegates to GapInfoService"""
        from services.gap_info_service import GapInfoService

        return await GapInfoService.save(self, refresh_timestamp=refresh_timestamp)

    def __str__(self):
        return f"GapInfo({self.status.value}, orig={self.original_gap}, det={self.detected_gap})"
