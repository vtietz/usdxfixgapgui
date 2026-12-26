import logging
import os
from typing import Optional
from common.config import Config
from utils.result_types import DetectGapResult
from utils.gap_detection.alignment import ChartTiming
from utils.providers import get_detection_provider

logger = logging.getLogger(__name__)


class DetectGapOptions:
    """Options for gap detection."""

    def __init__(
        self,
        audio_file: str,
        tmp_root: str,
        original_gap: int,
        audio_length: Optional[int] = None,
        default_detection_time: int = 60,
        silence_detect_params: str = "silencedetect=noise=-10dB:d=0.2",
        overwrite: bool = False,
        config: Optional[Config] = None,
        chart: ChartTiming = ChartTiming(),
    ):
        self.audio_file = audio_file
        self.tmp_root = tmp_root
        self.original_gap = original_gap
        self.audio_length = audio_length
        self.default_detection_time = default_detection_time
        self.silence_detect_params = silence_detect_params
        self.overwrite = overwrite
        self.config = config  # Configuration for provider selection
        self.chart = chart  # Opening phrases the vocals are compared with


def get_vocals_file(
    audio_file,
    temp_root,
    destination_vocals_filepath,
    duration: int = 60,
    overwrite=False,
    check_cancellation=None,
    config: Optional[Config] = None,
):
    """
    Get vocals file using configured detection provider.

    Delegates to the appropriate provider based on config settings.
    """
    logger.debug(f"Getting vocals file for {audio_file}...")

    if audio_file is None or os.path.exists(audio_file) is False:
        raise Exception(f"Audio file not found: {audio_file}")

    if not overwrite and os.path.exists(destination_vocals_filepath):
        logger.debug(f"Vocals file already exists: {destination_vocals_filepath}")
        return destination_vocals_filepath

    # Config is required for provider selection
    if not config:
        raise Exception("Config is required for gap detection.")

    provider = get_detection_provider(config)
    return provider.get_vocals_file(
        audio_file, temp_root, destination_vocals_filepath, duration, overwrite, check_cancellation
    )


def perform(options: DetectGapOptions, check_cancellation=None) -> DetectGapResult:
    """
    Perform gap detection with the given options.
    Returns a DetectGapResult with an explicit outcome and, if the vocals support one, the detected gap.
    """
    from utils.gap_detection import perform

    if not options.config:
        raise ValueError("Config is required for gap detection")

    logger.debug("Using gap detection pipeline")
    return perform(
        audio_file=options.audio_file,
        tmp_root=options.tmp_root,
        original_gap=options.original_gap,
        audio_length=options.audio_length,
        default_detection_time=options.default_detection_time,
        config=options.config,
        overwrite=options.overwrite,
        chart=options.chart,
        check_cancellation=check_cancellation,
    )
