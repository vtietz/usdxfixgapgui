"""Tier-2 scanner tests: region scanning with real file I/O and a stubbed separator."""

import numpy as np
import pytest

from test_utils.audio_factory import InstrumentBed, VocalEvent, build_stereo_test
from test_utils.separation_stub import stub_separate_vocals_chunk
from utils.providers.exceptions import DetectionFailedError
from utils.providers.mdx.vocal_scanner import VocalScanner
from utils.providers.mdx.vocals_cache import VocalsCache


@pytest.fixture
def make_scanner(tmp_path, mdx_config_tight):
    """Build a scanner for vocals at the given onsets. separated_seconds collects the separator workload."""

    def _make(onsets_ms, duration_ms=60000, sr=44100, config=mdx_config_tight, phrase_ms=2000):
        audio = build_stereo_test(
            output_path=tmp_path / "song.wav",
            sr=sr,
            duration_ms=duration_ms,
            vocal_events=[VocalEvent(onset_ms=o, duration_ms=phrase_ms, fade_in_ms=20) for o in onsets_ms],
            instrument_bed=InstrumentBed(noise_floor_db=-30.0),
        )
        separated_seconds = []

        def separate(waveform, sample_rate, check_cancellation):
            separated_seconds.append(waveform.shape[1] / sample_rate)
            return stub_separate_vocals_chunk(None, waveform, sample_rate, "cpu", False, check_cancellation)

        return VocalScanner(audio.path, config, separate, VocalsCache()), separated_seconds

    return _make


# 11500 to 13500 crosses the first section boundary, 24000 lies exactly on the second
ONSETS_MS = [2000, 11500, 18000, 24000, 41000]


@pytest.mark.parametrize("sr", [44100, 48000, 11025])
def test_onsets_are_source_relative_across_sections(make_scanner, sr):
    scanner, _ = make_scanner(ONSETS_MS, sr=sr)
    activity = scanner.scan(0, 60000)
    assert activity.onsets_ms == pytest.approx(ONSETS_MS, abs=40)


def test_later_region_keeps_source_time(make_scanner):
    scanner, _ = make_scanner(ONSETS_MS)
    activity = scanner.scan(30000, 50000)
    assert activity.start_ms == 24000
    assert activity.onsets_ms[-1] == pytest.approx(41000, abs=40)


def test_growing_region_only_separates_new_audio(make_scanner):
    scanner, separated_seconds = make_scanner(ONSETS_MS)
    scanner.scan(13000, 23000)
    assert len(separated_seconds) == 1
    grown = scanner.scan(0, 35000)
    assert len(separated_seconds) == 3
    assert grown.onsets_ms == pytest.approx(ONSETS_MS[:4], abs=40)


def test_region_is_clamped_to_audio(make_scanner):
    scanner, _ = make_scanner([1000, 14000], duration_ms=20000)
    activity = scanner.scan(-30000, 90000)
    assert activity.start_ms == 0
    assert len(activity.active) * activity.hop_ms == pytest.approx(20000, abs=40)
    assert activity.onsets_ms == pytest.approx([1000, 14000], abs=40)


def test_region_beyond_audio_is_empty(make_scanner):
    scanner, _ = make_scanner([1000], duration_ms=20000)
    activity = scanner.scan(50000, 60000)
    assert activity.onsets_ms == []
    assert len(activity.active) == 0


def test_resampling_keeps_timing(make_scanner, mdx_config_tight):
    mdx_config_tight.resample_hz = 32000
    scanner, _ = make_scanner(ONSETS_MS, sr=48000, config=mdx_config_tight)
    assert scanner.scan(0, 60000).onsets_ms == pytest.approx(ONSETS_MS, abs=40)


def test_silent_stem_has_no_onset(make_scanner):
    scanner, _ = make_scanner([])
    activity = scanner.scan(0, 60000)
    assert activity.onsets_ms == []
    assert not np.any(activity.active)


def test_cancellation_stops_scan(make_scanner):
    scanner, separated_seconds = make_scanner(ONSETS_MS)
    with pytest.raises(DetectionFailedError, match="cancelled by user"):
        scanner.scan(0, 60000, check_cancellation=lambda: len(separated_seconds) >= 2)
    assert len(separated_seconds) == 2
