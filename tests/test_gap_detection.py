"""Unit tests for gap detection pipeline.

Tests each pipeline step independently to ensure correctness,
then validates end-to-end integration.
"""

import pytest
from unittest.mock import Mock, patch

from utils.gap_detection.pipeline import (
    GapDetectionContext,
    validate_inputs,
    calculate_detection_time,
    normalize_context,
    perform,
)
from utils.gap_detection.alignment import ChartTiming
from utils.result_types import DetectGapResult, DetectionOutcome
from test_utils.activity_factory import build_activity
from test_utils.config_stub import ConfigStub

PHRASES = ((0.0, 1500.0), (2300.0, 4000.0), (5500.0, 6500.0), (7400.0, 9600.0), (11000.0, 12000.0))


class TestValidateInputs:
    """Test input validation with clear error messages."""

    def test_rejects_missing_audio_file_path(self):
        """Validation catches missing audio file path."""
        with pytest.raises(ValueError, match="Audio file path is required"):
            validate_inputs("", 5000, None, Mock())

    def test_rejects_nonexistent_audio_file(self):
        """Validation catches nonexistent audio file."""
        with pytest.raises(FileNotFoundError, match="Audio file not found"):
            validate_inputs("/nonexistent/file.mp3", 5000, None, Mock())

    def test_accepts_negative_gap(self):
        """A saved negative GAP can be detected again."""
        context = normalize_context(__file__, "/tmp", -600, 60000, 60, ConfigStub(), False)
        assert context.original_gap_ms == -600

    def test_rejects_negative_audio_length(self):
        """Validation catches negative audio length."""
        with pytest.raises(ValueError, match="Audio length cannot be negative"):
            validate_inputs(__file__, 5000, -100, Mock())

    def test_rejects_missing_config(self):
        """Validation catches missing config."""
        with pytest.raises(ValueError, match="Config is required"):
            validate_inputs(__file__, 5000, None, None)

    def test_accepts_valid_inputs(self):
        """Validation passes for valid inputs."""
        # Should not raise
        validate_inputs(__file__, 5000, 120000, Mock())


class TestCalculateDetectionTime:
    """Test detection time window calculation."""

    def test_default_sufficient_for_small_gap(self):
        """Default detection time used when gap is small."""
        result = calculate_detection_time(5000, 60)
        assert result == 90  # 60 * 1.5 = 90

    def test_increments_for_large_gap(self):
        """Detection time incremented when gap exceeds default."""
        result = calculate_detection_time(65000, 60)  # 65s gap
        # 60s < 65s, so increment to 120s, then 120*1.5 = 180s
        assert result == 180

    def test_multiple_increments_for_very_large_gap(self):
        """Multiple increments for very large gaps."""
        result = calculate_detection_time(125000, 60)  # 125s gap
        # 60 < 125, increment to 120
        # 120 < 125, increment to 180
        # 180 * 1.5 = 270s
        assert result == 270

    def test_buffer_multiplier_applied(self):
        """50% buffer is added to detection time."""
        result = calculate_detection_time(10000, 30)  # 10s gap
        # 30s sufficient, 30 * 1.5 = 45s
        assert result == 45


class TestGapDetectionContext:
    """Test context validation."""

    def test_validates_on_construction(self):
        """Context validates inputs during construction."""
        with pytest.raises(FileNotFoundError):
            GapDetectionContext(
                audio_file="/nonexistent.mp3",
                original_gap_ms=5000,
                detection_time_sec=60,
                audio_length_ms=120000,
                tmp_root="/tmp",
                config=Mock(),
                overwrite=False,
                start_window_sec=30,
                window_increment_sec=15,
                window_max_sec=90,
            )

    def test_accepts_valid_context(self):
        """Context constructed successfully with valid inputs."""
        ctx = GapDetectionContext(
            audio_file=__file__,
            original_gap_ms=5000,
            detection_time_sec=60,
            audio_length_ms=120000,
            tmp_root="/tmp",
            config=Mock(),
            overwrite=False,
            start_window_sec=30,
            window_increment_sec=15,
            window_max_sec=90,
        )
        assert ctx.audio_file == __file__
        assert ctx.original_gap_ms == 5000


class TestNormalizeContext:
    """Test context normalization."""

    @patch("utils.gap_detection.pipeline.audio")
    def test_detects_audio_length_when_missing(self, mock_audio):
        """Normalizer detects audio length if not provided."""
        mock_audio.get_audio_duration.return_value = 120.5

        mock_config = Mock()
        mock_config.vocal_start_window_sec = 30
        mock_config.vocal_window_increment_sec = 15
        mock_config.vocal_window_max_sec = 90

        ctx = normalize_context(
            audio_file=__file__,
            tmp_root="/tmp",
            original_gap=5000,
            audio_length=None,
            default_detection_time=60,
            config=mock_config,
            overwrite=False,
        )

        assert ctx.audio_length_ms == 120500  # 120.5s * 1000
        mock_audio.get_audio_duration.assert_called_once()

    def test_uses_provided_audio_length(self):
        """Normalizer uses provided audio length."""
        mock_config = Mock()
        mock_config.vocal_start_window_sec = 30
        mock_config.vocal_window_increment_sec = 15
        mock_config.vocal_window_max_sec = 90

        ctx = normalize_context(
            audio_file=__file__,
            tmp_root="/tmp",
            original_gap=5000,
            audio_length=100000,
            default_detection_time=60,
            config=mock_config,
            overwrite=False,
        )

        assert ctx.audio_length_ms == 100000

    def test_calculates_detection_time(self):
        """Normalizer calculates appropriate detection time."""
        ctx = normalize_context(
            audio_file=__file__,
            tmp_root="/tmp",
            original_gap=5000,
            audio_length=120000,
            default_detection_time=60,
            config=Mock(),
            overwrite=False,
        )

        # 60s * 1.5 = 90s
        assert ctx.detection_time_sec == 90


class TestPerform:
    """Test end-to-end pipeline orchestration."""

    @staticmethod
    def _run(vocal_phrases, original_gap, chart=ChartTiming(PHRASES)):
        provider = Mock()
        provider.get_method_name.return_value = "mdx"
        provider.get_vocals_file.return_value = "/tmp/song/vocals.wav"
        provider.detect_vocal_activity.side_effect = lambda _file, start, end, _cancel: build_activity(
            vocal_phrases, max(0.0, start), end
        )
        provider.compute_confidence.return_value = 0.95
        with (
            patch("utils.gap_detection.pipeline.get_detection_provider", return_value=provider),
            patch("utils.gap_detection.pipeline.files") as mock_files,
        ):
            mock_files.get_vocals_path.return_value = "/tmp/song/vocals.wav"
            result = perform(
                audio_file=__file__,
                tmp_root="/tmp",
                original_gap=original_gap,
                audio_length=120000,
                default_detection_time=60,
                config=ConfigStub(),
                overwrite=False,
                chart=chart,
            )
        assert isinstance(result, DetectGapResult)
        return result, provider

    def test_successful_detection(self):
        """A supported alignment yields a concrete GAP."""
        result, _ = self._run([(5500 + s, 5500 + e) for s, e in PHRASES], original_gap=5000)

        assert result.outcome == DetectionOutcome.SUPPORTED
        assert result.detected_gap == 5500
        assert result.silence_periods == [(0.0, 5500.0)]
        assert result.detection_method == "mdx"
        assert result.confidence == 0.95

    def test_genuine_zero_is_a_result(self):
        """Vocals starting with the audio give a supported GAP of 0."""
        result, _ = self._run(PHRASES, original_gap=900)

        assert result.outcome == DetectionOutcome.SUPPORTED
        assert result.detected_gap == 0
        assert result.detected_gap_ms == 0
        assert result.silence_periods == []

    def test_missing_onset_is_not_zero(self):
        """Without vocals there is no GAP, no onset strength, and the search was widened to its limit."""
        result, provider = self._run([], original_gap=5000)

        assert result.outcome == DetectionOutcome.NO_ONSET
        assert result.detected_gap is None
        assert result.detected_gap_ms is None
        assert result.silence_periods == []
        provider.compute_confidence.assert_not_called()
        starts = [call.args[1] for call in provider.detect_vocal_activity.call_args_list]
        assert starts == [5000 - radius * 1000 for radius in (12, 18, 24, 30, 36)]

    def test_widens_search_for_distant_alignment(self):
        """A GAP that is off by more than the first radius is found by a wider search."""
        result, provider = self._run([(25000 + s, 25000 + e) for s, e in PHRASES], original_gap=5000)

        assert result.detected_gap == 25000
        assert 1 < provider.detect_vocal_activity.call_count < 5

    def test_unverifiable_chart_is_uncertain_after_one_search(self):
        """Widening cannot help a chart without enough phrases."""
        chart = ChartTiming(PHRASES[:1])
        result, provider = self._run([(5000.0, 6500.0)], original_gap=5000, chart=chart)

        assert result.outcome == DetectionOutcome.UNCERTAIN
        assert result.detected_gap is None
        assert provider.detect_vocal_activity.call_count == 1

    def test_raises_on_invalid_inputs(self):
        """Pipeline raises appropriate errors for invalid inputs."""
        with pytest.raises(FileNotFoundError):
            perform(
                audio_file="/nonexistent.mp3",
                tmp_root="/tmp",
                original_gap=5000,
                audio_length=120000,
                default_detection_time=60,
                config=Mock(),
                overwrite=False,
                chart=ChartTiming(),
            )
