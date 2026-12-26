"""Gap detection pipeline.

Input -> Validate -> Normalize -> Separate vocals -> Align chart -> Output

I/O happens in the detection provider. The alignment decision is pure logic in utils.gap_detection.alignment.
"""

import logging
import os
from dataclasses import dataclass
from typing import Optional, Callable

import utils.audio as audio
import utils.files as files
from common.config import Config
from utils.gap_detection.alignment import AlignmentResult, ChartAligner, ChartTiming
from utils.providers import IDetectionProvider, get_detection_provider
from utils.result_types import DetectGapResult, DetectionOutcome

logger = logging.getLogger(__name__)


@dataclass
class GapDetectionContext:
    """Immutable context for gap detection pipeline.

    Contains all parameters needed for detection in a validated,
    normalized format. This eliminates parameter passing complexity
    and ensures consistency across pipeline steps.
    """

    audio_file: str
    original_gap_ms: float
    detection_time_sec: int
    audio_length_ms: Optional[int]
    tmp_root: str
    config: Config
    overwrite: bool
    start_window_sec: int = 30
    window_increment_sec: int = 15
    window_max_sec: int = 90

    def __post_init__(self):
        """Validate inputs immediately after construction."""
        if not self.audio_file:
            raise ValueError("Audio file path is required")
        if not os.path.exists(self.audio_file):
            raise FileNotFoundError(f"Audio file not found: {self.audio_file}")
        if not self.config:
            raise ValueError("Config is required for gap detection")


def validate_inputs(audio_file: str, original_gap: int, audio_length: Optional[int], config: Optional[Config]) -> None:
    """Validate gap detection inputs with clear error messages.

    Args:
        audio_file: Path to audio file
        original_gap: Original gap value in milliseconds, negative if the chart starts before the recording
        audio_length: Optional audio length in milliseconds
        config: Configuration object

    Raises:
        ValueError: If inputs are invalid
        FileNotFoundError: If audio file doesn't exist
    """
    if not audio_file:
        raise ValueError("Audio file path is required")

    if not os.path.exists(audio_file):
        raise FileNotFoundError(f"Audio file not found: {audio_file}")

    if audio_length is not None and audio_length < 0:
        raise ValueError(f"Audio length cannot be negative: {audio_length}")

    if not config:
        raise ValueError("Config is required for gap detection")


def calculate_detection_time(original_gap_ms: float, default_detection_time_sec: int) -> int:
    """Calculate optimal detection time window.

    Ensures detection window is large enough to capture the gap.
    Uses a 1.5x multiplier to provide buffer beyond the expected gap.

    Args:
        original_gap_ms: Original gap in milliseconds
        default_detection_time_sec: Default detection window in seconds

    Returns:
        Detection time in seconds

    Example:
        >>> calculate_detection_time(5000, 60)  # 5s gap, 60s default
        60  # Default is sufficient
        >>> calculate_detection_time(65000, 60)  # 65s gap
        97  # (60 + 60) * 1.5 = 180s, but incremented to 120 then 1.5x = 180
    """
    detection_time_sec = default_detection_time_sec
    original_gap_sec = original_gap_ms / 1000

    # Increment detection time until it's larger than the gap
    while detection_time_sec <= original_gap_sec:
        detection_time_sec += default_detection_time_sec

    # Add 50% buffer
    detection_time_sec = detection_time_sec + int(detection_time_sec / 2)

    return detection_time_sec


def normalize_context(
    audio_file: str,
    tmp_root: str,
    original_gap: int,
    audio_length: Optional[int],
    default_detection_time: int,
    config: Config,
    overwrite: bool,
    check_cancellation: Optional[Callable] = None,
) -> GapDetectionContext:
    """Normalize inputs into immutable detection context.

    Converts raw inputs into validated, normalized context object.
    Handles audio length detection if not provided.

    Args:
        audio_file: Path to audio file
        tmp_root: Temporary directory root
        original_gap: Original gap in milliseconds
        audio_length: Optional audio length in milliseconds
        default_detection_time: Default detection window in seconds
        config: Configuration object
        overwrite: Whether to overwrite existing files
        check_cancellation: Optional cancellation callback

    Returns:
        GapDetectionContext with normalized values
    """
    # Validate inputs first
    validate_inputs(audio_file, original_gap, audio_length, config)

    # Detect audio length if not provided
    if audio_length is None:
        duration = audio.get_audio_duration(audio_file, check_cancellation)
        audio_length = int(duration * 1000) if duration else None

    # Calculate detection time
    detection_time = calculate_detection_time(float(original_gap), default_detection_time)

    return GapDetectionContext(
        audio_file=audio_file,
        original_gap_ms=float(original_gap),
        detection_time_sec=detection_time,
        audio_length_ms=audio_length,
        tmp_root=tmp_root,
        config=config,
        overwrite=overwrite,
        start_window_sec=config.vocal_start_window_sec,
        window_increment_sec=config.vocal_window_increment_sec,
        window_max_sec=config.vocal_window_max_sec,
    )


def get_or_create_vocals(ctx: GapDetectionContext, check_cancellation: Optional[Callable] = None, provider=None) -> str:
    """Get or create vocals file for detection.

    I/O boundary - handles file system operations.

    Args:
        ctx: Detection context
        check_cancellation: Optional cancellation callback
        provider: Optional detection provider (reused if provided)

    Returns:
        Path to vocals file
    """
    tmp_path = files.get_tmp_path(ctx.tmp_root, ctx.audio_file)
    destination_vocals_file = files.get_vocals_path(tmp_path)

    logger.debug(f"Destination vocals file: {destination_vocals_file}")

    # Check if vocals file already exists
    if os.path.exists(destination_vocals_file) and not ctx.overwrite:
        logger.debug(f"Using existing vocals file: {destination_vocals_file}")
        return destination_vocals_file

    # Get provider if not provided (for reuse)
    if provider is None:
        provider = get_detection_provider(ctx.config)

    vocals_file = provider.get_vocals_file(
        ctx.audio_file, ctx.tmp_root, destination_vocals_file, ctx.detection_time_sec, ctx.overwrite, check_cancellation
    )

    return vocals_file


def find_alignment(
    ctx: GapDetectionContext, chart: ChartTiming, provider: IDetectionProvider, check_cancellation: Optional[Callable]
) -> AlignmentResult:
    """Align the chart with the vocals, widening the search around the current GAP until a shift is supported.

    Args:
        ctx: Detection context
        chart: Opening phrases of the chart
        provider: Detection provider
        check_cancellation: Optional cancellation callback

    Returns:
        First supported alignment, otherwise the result of the widest search
    """
    radius_sec = ctx.start_window_sec
    while True:
        radius_ms = radius_sec * 1000.0
        activity = provider.detect_vocal_activity(
            ctx.audio_file,
            ctx.original_gap_ms + chart.first_start_ms - radius_ms,
            ctx.original_gap_ms + chart.end_ms + radius_ms,
            check_cancellation,
        )
        result = ChartAligner(activity, chart).align(ctx.original_gap_ms, radius_ms, ctx.config.gap_tolerance)
        logger.debug("Search radius %ss: %s (%s)", radius_sec, result.outcome.value, result.reason)

        exhausted = radius_sec >= ctx.window_max_sec or ctx.window_increment_sec <= 0
        if exhausted or result.outcome == DetectionOutcome.SUPPORTED or not chart.can_be_verified:
            return result
        radius_sec = min(radius_sec + ctx.window_increment_sec, ctx.window_max_sec)


def compute_confidence_score(
    ctx: GapDetectionContext, detected_gap_ms: float, check_cancellation: Optional[Callable] = None, provider=None
) -> Optional[float]:
    """Compute confidence score for detection.

    Args:
        ctx: Detection context
        detected_gap_ms: Detected gap in milliseconds
        check_cancellation: Optional cancellation callback
        provider: Optional detection provider (reused if provided)

    Returns:
        Confidence score 0.0-1.0, or None if computation fails
    """
    try:
        # Get provider if not provided (for reuse)
        if provider is None:
            provider = get_detection_provider(ctx.config)

        confidence = provider.compute_confidence(ctx.audio_file, detected_gap_ms, check_cancellation=check_cancellation)
        logger.debug(f"Detection confidence: {confidence:.3f}")
        return confidence
    except Exception as e:
        logger.warning(f"Failed to compute confidence: {e}")
        return None


def perform(
    audio_file: str,
    tmp_root: str,
    original_gap: int,
    audio_length: Optional[int],
    default_detection_time: int,
    config: Config,
    overwrite: bool,
    chart: ChartTiming,
    check_cancellation: Optional[Callable] = None,
) -> DetectGapResult:
    """Gap detection pipeline.

    Args:
        audio_file: Path to audio file
        tmp_root: Temporary directory root
        original_gap: Original gap in milliseconds, used as search hint
        audio_length: Optional audio length in milliseconds
        default_detection_time: Default detection window in seconds
        config: Configuration object
        overwrite: Whether to overwrite existing files
        chart: Opening phrases of the chart, relative to the GAP
        check_cancellation: Optional cancellation callback

    Returns:
        DetectGapResult with an explicit outcome. It holds a GAP only if the vocals support one.

    Raises:
        ValueError: If inputs are invalid
        FileNotFoundError: If audio file not found
        DetectionFailedError: If detection fails or is cancelled
    """
    logger.debug("Detecting gap for %s", audio_file)

    ctx = normalize_context(
        audio_file, tmp_root, original_gap, audio_length, default_detection_time, config, overwrite, check_cancellation
    )

    # Create provider once for reuse across pipeline (avoid redundant model loads)
    provider = get_detection_provider(ctx.config)
    vocals_file = get_or_create_vocals(ctx, check_cancellation, provider)
    alignment = find_alignment(ctx, chart, provider, check_cancellation)

    result = DetectGapResult(
        outcome=alignment.outcome,
        reason=alignment.reason,
        detected_gap=None,
        silence_periods=[],
        vocals_file=vocals_file,
        alignment_confidence=alignment.confidence,
        detection_method=provider.get_method_name(),
    )
    if alignment.gap_ms is None:
        logger.info("No GAP proposal for %s: %s", audio_file, alignment.reason)
        return result

    first_note_ms = alignment.gap_ms + chart.first_start_ms
    result.detected_gap = round(alignment.gap_ms)
    result.detected_gap_ms = first_note_ms
    result.silence_periods = [(0.0, first_note_ms)] if first_note_ms > 0 else []
    result.confidence = compute_confidence_score(ctx, first_note_ms, check_cancellation, provider)
    logger.info("Detected GAP: %dms in %s (%s)", result.detected_gap, audio_file, alignment.reason)
    return result
