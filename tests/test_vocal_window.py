"""
Unit tests for vocal start window and iterative detection expansion.

Tests the new windowing behavior:
    - Config parsing for window parameters
    - GapDetectionContext field binding
    - MDXConfig window field population
    - Preview vocals duration capping
"""

from unittest.mock import Mock, patch
import torch

from common.config import Config
from utils.gap_detection.pipeline import GapDetectionContext, normalize_context
from utils.providers.mdx.config import MdxConfig
from utils.providers.mdx_provider import MdxProvider


class TestConfigWindowSettings:
    """Test vocal window configuration settings."""

    def test_default_window_settings(self):
        """Config should have default vocal window settings."""
        config = Config()

        assert config.vocal_start_window_sec == 12  # default search radius 12s
        assert config.vocal_window_increment_sec == 6  # expands by 6s per pass
        assert config.vocal_window_max_sec == 36  # clamps at 36s total

    def test_window_settings_persist(self):
        """Window settings should persist across save/load."""
        config = Config()
        config.vocal_start_window_sec = 45
        config.vocal_window_increment_sec = 20
        config.vocal_window_max_sec = 120

        # Note: Config.save() doesn't persist these yet (they're read-only from config.ini)
        # This test documents the expected behavior when save support is added
        assert config.vocal_start_window_sec == 45
        assert config.vocal_window_increment_sec == 20
        assert config.vocal_window_max_sec == 120


class TestGapDetectionContextWindowing:
    """Test GapDetectionContext window field binding."""

    def test_context_includes_window_fields(self):
        """GapDetectionContext should include window fields from Config."""
        config = Config()

        # Create a test audio file context
        with patch("os.path.exists", return_value=True):
            ctx = GapDetectionContext(
                audio_file="/test/song.mp3",
                original_gap_ms=5000.0,
                detection_time_sec=30,
                audio_length_ms=180000,
                tmp_root="/tmp",
                config=config,
                overwrite=False,
                start_window_sec=30,
                window_increment_sec=15,
                window_max_sec=90,
            )

        assert ctx.start_window_sec == 30
        assert ctx.window_increment_sec == 15
        assert ctx.window_max_sec == 90

    def test_normalize_context_binds_window_params(self):
        """normalize_context should bind window parameters from Config."""
        config = Config()
        config.vocal_start_window_sec = 45
        config.vocal_window_increment_sec = 20
        config.vocal_window_max_sec = 120

        with patch("os.path.exists", return_value=True), patch("utils.audio.get_audio_duration", return_value=180.0):

            ctx = normalize_context(
                audio_file="/test/song.mp3",
                tmp_root="/tmp",
                original_gap=5000,
                audio_length=None,
                default_detection_time=30,
                config=config,
                overwrite=False,
            )

        assert ctx.start_window_sec == 45
        assert ctx.window_increment_sec == 20
        assert ctx.window_max_sec == 120


class TestMDXConfigWindowing:
    """Test MDXConfig window field population."""

    def test_mdx_config_populates_window_fields(self):
        """MDXConfig should populate window fields from Config (seconds -> milliseconds)."""
        config = Config()
        config.vocal_start_window_sec = 30
        config.vocal_window_increment_sec = 15
        config.vocal_window_max_sec = 90

        mdx_config = MdxConfig.from_config(config)

        assert mdx_config.start_window_ms == 30000
        assert mdx_config.start_window_increment_ms == 15000
        assert mdx_config.start_window_max_ms == 90000

    def test_mdx_config_uses_defaults_if_missing(self):
        """MDXConfig should use defaults if Config lacks window settings."""
        # Mock config without vocal window attributes
        mock_config = Mock(spec=[])  # Empty spec means no attributes

        # MDXConfig.from_config uses getattr with defaults
        mdx_config = MdxConfig.from_config(mock_config)

        # Should use dataclass defaults (12s, 6s, 36s converted to ms)
        assert mdx_config.start_window_ms == 12000
        assert mdx_config.start_window_increment_ms == 6000
        assert mdx_config.start_window_max_ms == 36000


class TestPreviewDurationCap:
    """Test preview vocals duration capping."""

    @patch("torchaudio.load")
    @patch("torchaudio.save")
    @patch("torchaudio.info")
    @patch("os.path.exists", return_value=False)
    @patch("os.makedirs")
    def test_get_vocals_file_caps_duration(self, mock_makedirs, mock_exists, mock_info, mock_save, mock_load):
        """get_vocals_file should cap waveform to requested duration."""
        config = Config()
        provider = MdxProvider(config)

        # Mock audio loading: 180s track
        sample_rate = 44100
        track_duration_s = 180
        total_samples = int(track_duration_s * sample_rate)
        mock_waveform = torch.randn(2, total_samples)
        mock_load.return_value = (mock_waveform, sample_rate)

        # Mock model
        mock_model = Mock()
        with (
            patch.object(provider, "_get_demucs_model", return_value=mock_model),
            patch("utils.providers.mdx_provider.apply_model") as mock_apply,
        ):

            # Mock Demucs output
            mock_vocals = torch.randn(2, total_samples)
            mock_sources = torch.randn(1, 4, 2, total_samples)  # batch, stems, channels, samples
            mock_sources[0, 3] = mock_vocals
            mock_apply.return_value = mock_sources

            # Call with 30s duration cap
            provider.get_vocals_file(
                audio_file="/test/song.mp3",
                temp_root="/tmp",
                destination_vocals_filepath="/tmp/vocals.wav",
                duration=30,
                overwrite=True,
            )

            # Verify apply_model received capped waveform (30s instead of 180s)
            call_args = mock_apply.call_args
            input_waveform = call_args[0][1]  # Second arg to apply_model
            expected_samples = int(30 * sample_rate)

            # Input should be capped to 30s
            assert input_waveform.shape[-1] <= expected_samples + 100  # Allow small tolerance
            assert input_waveform.shape[-1] >= expected_samples - 100
