"""Tier-1 onset detection tests: energy-based onset detection (synthetic).

Manipulates sys.path for test isolation (not production code) -> allow E402.
"""

# flake8: noqa: E402  (tests intentionally adjust sys.path before project imports)

import os
import sys
from pathlib import Path

import numpy as np
import pytest

# Add src to path early for local (editable) imports when running tests from repo root
SRC_ROOT = Path(__file__).parent.parent.parent / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from utils.providers.mdx.config import MdxConfig  # noqa: E402
from utils.providers.mdx.detection import compute_rms, detect_vocal_activity  # noqa: E402
from test_utils import synth, visualize  # noqa: E402


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def mdx_cfg_default():
    """Default MdxConfig for testing."""
    return MdxConfig()

@pytest.fixture
def mdx_cfg_sensitive(mdx_config_sensitive):
    """Legacy high-sensitivity profile used for regression scenarios."""
    return mdx_config_sensitive


@pytest.fixture
def artifact_dir(tmp_path):
    """
    Artifact directory for preview images.

    If GAP_WRITE_DOCS=1, writes to docs/gap-tests/tier1/
    Otherwise uses tmp_path for CI cleanliness.
    """
    if os.environ.get("GAP_WRITE_DOCS") == "1":
        docs_path = Path(__file__).parent.parent.parent / "docs" / "gap-tests" / "tier1"
        docs_path.mkdir(parents=True, exist_ok=True)
        return docs_path
    return tmp_path


# ============================================================================
# Helpers
# ============================================================================


def first_onset(vocal_audio: np.ndarray, sample_rate: int, config: MdxConfig) -> float | None:
    """Return the first onset candidate of a vocal stem that starts at 0 ms."""
    frame_samples = int(config.frame_duration_ms * sample_rate / 1000)
    rms_values = compute_rms(vocal_audio, frame_samples, config.hop_duration_ms * sample_rate / 1000)
    return next(iter(detect_vocal_activity(rms_values, 0.0, config).onsets_ms), None)


def assert_onset(actual_ms: float | None, truth_ms: float, tol_ms: float, scenario: str):
    """Assert onset detection within tolerance."""
    if actual_ms is None:
        pytest.fail(f"{scenario}: No onset detected (expected {truth_ms:.1f}ms)")

    error_ms = abs(actual_ms - truth_ms)
    assert error_ms <= tol_ms, (
        f"{scenario}: Onset error {error_ms:.1f}ms exceeds tolerance {tol_ms:.1f}ms "
        f"(detected={actual_ms:.1f}ms, truth={truth_ms:.1f}ms)"
    )


def write_preview_if_enabled(
    wave: np.ndarray, sr: int, truth_ms: float, detected_ms: float | None, scenario_name: str, artifact_dir: Path
):
    """Write waveform preview if GAP_WRITE_DOCS is enabled."""
    if os.environ.get("GAP_WRITE_DOCS") == "1":
        out_path = artifact_dir / f"{scenario_name}.png"
        error_str = f"Δ{detected_ms - truth_ms:+.1f}ms" if detected_ms else "NONE"
        base_name = scenario_name.replace("-", " ").title()
        if detected_ms is not None:
            title = f"{base_name} | Truth={truth_ms:.0f}ms, Detected={detected_ms:.0f}ms " f"({error_str})"
        else:
            title = f"{base_name} | Truth={truth_ms:.0f}ms, NOT DETECTED"
        visualize.save_waveform_preview(wave, sr, title, truth_ms, detected_ms, str(out_path), rms_overlay=True)


# ============================================================================
# Test Scenarios
# ============================================================================


def test_01_abrupt_onset(mdx_cfg_default, artifact_dir):
    """
    Scenario 1: Abrupt onset (easy detection).

    Clean tone starting immediately without fade-in.
    Validates threshold crossing and sustained min duration.
    """
    onset_ms = 1500
    wave, meta = synth.build_vocal_onset(
        duration_ms=6000,
        onset_ms=onset_ms,
        fade_in_ms=0,
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )

    detected = first_onset(wave, meta["sr"], mdx_cfg_default)

    write_preview_if_enabled(wave, meta["sr"], onset_ms, detected, "01-abrupt-onset", artifact_dir)
    assert_onset(detected, onset_ms, tol_ms=50, scenario="01-abrupt-onset")


def test_02_gradual_fade_in(mdx_cfg_default, artifact_dir):
    """
    Scenario 2: Gradual fade-in (slow energy rise).

    Tone with 1000ms linear fade-in from onset.
    Validates derivative refinement finds first consistent rise.
    """
    onset_ms = 1500
    wave, meta = synth.build_vocal_onset(
        duration_ms=8000,
        onset_ms=onset_ms,
        fade_in_ms=1000,
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )

    detected = first_onset(wave, meta["sr"], mdx_cfg_default)

    write_preview_if_enabled(wave, meta["sr"], onset_ms, detected, "02-gradual-fade-in", artifact_dir)
    assert_onset(detected, onset_ms, tol_ms=200, scenario="02-gradual-fade-in")


def test_02b_very_gradual_fade_in(mdx_cfg_default, artifact_dir):
    """
    Scenario 2b: Very gradual fade-in (2 second slow rise).

    This test validates the improved sensitivity settings that catch
    early vocals in songs with very slow fade-ins. Would fail with
    old conservative settings (snr=6.5, abs=0.020, hysteresis=300).

    With new optimized settings (snr=5.0, abs=0.015, hysteresis=400),
    detection should be within ±300ms of actual onset.
    """
    onset_ms = 2000
    wave, meta = synth.build_vocal_onset(
        duration_ms=10000,
        onset_ms=onset_ms,
        fade_in_ms=2000,  # Very slow 2-second fade-in
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=200.0,
        harmonics=4,
        sr=44100,
    )

    detected = first_onset(wave, meta["sr"], mdx_cfg_default)

    write_preview_if_enabled(wave, meta["sr"], onset_ms, detected, "02b-very-gradual-fade-in", artifact_dir)
    # Tighter tolerance with improved settings - should catch onset within 300ms
    assert_onset(detected, onset_ms, tol_ms=300, scenario="02b-very-gradual-fade-in")


def test_03_breathy_start(mdx_cfg_default, artifact_dir):
    """
    Scenario 3: Breathy start (low-level noise pre-roll).

    300ms breath noise at -40dB before vocal onset with 200ms fade-in.
    Note: Algorithm will detect breath+vocal rising energy, not purely the vocal onset.
    Validates energy detection in presence of pre-vocal breath artifacts.
    """
    onset_ms = 1500
    breath_ms = 300
    vocal_start_ms = onset_ms - breath_ms  # Where breath+vocal energy actually starts

    wave, meta = synth.build_vocal_onset(
        duration_ms=8000,
        onset_ms=onset_ms,
        fade_in_ms=200,
        breath_ms=breath_ms,
        breath_db=-40.0,  # Quieter breath
        noise_floor_db=-60.0,
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )

    detected = first_onset(wave, meta["sr"], mdx_cfg_default)

    write_preview_if_enabled(wave, meta["sr"], onset_ms, detected, "03-breathy-start", artifact_dir)
    # Expect detection somewhere between breath start and vocal onset
    # since breath+vocal creates rising energy profile
    assert detected is not None, "03-breathy-start: No onset detected"
    assert vocal_start_ms - 100 <= detected <= onset_ms + 150, (
        f"03-breathy-start: Detected at {detected:.1f}ms, expected between "
        f"{vocal_start_ms - 100:.1f}ms (breath start) and {onset_ms + 150:.1f}ms (vocal onset)"
    )


def test_04_quiet_vocals_near_threshold(mdx_cfg_default, artifact_dir):
    """
    Scenario 4: Quiet vocals near threshold (low SNR).

    Reduced amplitude so early RMS barely exceeds combined threshold.
    Validates combined threshold logic (max of absolute and SNR threshold).
    """
    onset_ms = 1500
    # Build at normal amplitude first
    wave, meta = synth.build_vocal_onset(
        duration_ms=6000,
        onset_ms=onset_ms,
        fade_in_ms=200,
        breath_ms=0,
        noise_floor_db=-50.0,  # Higher noise floor
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )

    # Reduce overall amplitude to make vocals quieter (just above threshold)
    # Target: RMS slightly above onset_abs_threshold (0.008) and SNR threshold
    wave = wave * 0.15

    detected = first_onset(wave, meta["sr"], mdx_cfg_default)

    write_preview_if_enabled(wave, meta["sr"], onset_ms, detected, "04-quiet-vocals", artifact_dir)
    assert_onset(detected, onset_ms, tol_ms=250, scenario="04-quiet-vocals")


def test_04b_very_quiet_vocals_early_start(mdx_cfg_sensitive, artifact_dir):
    """
    Scenario 4b: Normal vocals with early onset, later getting louder (Britney Spears scenario).

    Real-world case: vocals start at normal volume at expected gap (~500ms),
    but get significantly louder later (~7000ms). With conservative settings,
    detector might skip the normal early onset and find the louder later one.

    Simulates: silence → normal vocals at 500ms → much louder vocals at 7000ms
    """
    early_onset_ms = 500
    loud_onset_ms = 7000

    # Build silence + normal early vocals + louder late vocals
    silence_duration_ms = early_onset_ms
    normal_segment_ms = loud_onset_ms - early_onset_ms
    loud_segment_ms = 3000

    # Build components
    silence = synth.pad_silence(silence_duration_ms, sr=44100)

    # Normal volume vocals (amplitude 0.55) with 200ms fade-in
    normal_vocals, _ = synth.build_vocal_onset(
        duration_ms=normal_segment_ms,
        onset_ms=0,  # Relative to this segment
        fade_in_ms=200,
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=200.0,
        harmonics=4,
        sr=44100,
    )
    normal_vocals = normal_vocals * 0.55  # Normal volume - not much quieter than later vocals

    # Much louder vocals (amplitude 0.7 - only ~27% louder)
    loud_vocals, _ = synth.build_vocal_onset(
        duration_ms=loud_segment_ms,
        onset_ms=0,
        fade_in_ms=100,
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )
    loud_vocals = loud_vocals * 0.7  # Louder but not dramatically so

    # Mix all segments
    wave = synth.mix_signals([silence, normal_vocals, loud_vocals])
    wave = synth.add_noise_floor(wave, level_db=-60.0, sr=44100)
    wave = synth.normalize_peak(wave, peak=0.9)

    detected = first_onset(wave, 44100, mdx_cfg_sensitive)

    write_preview_if_enabled(wave, 44100, early_onset_ms, detected, "04b-normal-early-vocals", artifact_dir)

    # Should detect the early normal onset, NOT the later louder one
    # Allow tolerance for fade-in detection
    assert detected is not None, "04b-normal-early-vocals: No onset detected"
    assert early_onset_ms - 200 <= detected <= early_onset_ms + 500, (
        f"04b-normal-early-vocals: Should detect normal early onset at ~{early_onset_ms}ms, "
        f"not louder late onset at ~{loud_onset_ms}ms. Detected: {detected:.1f}ms"
    )


def test_04b_default_profile_keeps_quiet_phrase_before_louder_one(mdx_cfg_default, artifact_dir):
    """A quiet first phrase inside the noise estimation window is not mistaken for noise."""

    early_onset_ms = 500
    loud_onset_ms = 7000

    silence = synth.pad_silence(early_onset_ms, sr=44100)
    normal_vocals, _ = synth.build_vocal_onset(
        duration_ms=loud_onset_ms - early_onset_ms,
        onset_ms=0,
        fade_in_ms=200,
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=200.0,
        harmonics=4,
        sr=44100,
    )
    normal_vocals = normal_vocals * 0.55
    loud_vocals, _ = synth.build_vocal_onset(
        duration_ms=3000,
        onset_ms=0,
        fade_in_ms=100,
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )
    loud_vocals = loud_vocals * 0.7

    wave = synth.mix_signals([silence, normal_vocals, loud_vocals])
    wave = synth.add_noise_floor(wave, level_db=-60.0, sr=44100)
    wave = synth.normalize_peak(wave, peak=0.9)

    detected = first_onset(wave, 44100, mdx_cfg_default)

    write_preview_if_enabled(wave, 44100, early_onset_ms, detected, "04b-default-quiet-before-loud", artifact_dir)
    assert_onset(detected, early_onset_ms, tol_ms=200, scenario="04b-default-quiet-before-loud")


def test_05_high_noise_floor(mdx_cfg_default, artifact_dir):
    """
    Scenario 5: High noise floor baseline.

    Noise floor at -24dB with adequate tone amplitude to exceed noise + k*sigma.
    Validates SNR threshold scales with sigma.
    """
    onset_ms = 1500
    wave, meta = synth.build_vocal_onset(
        duration_ms=6000,
        onset_ms=onset_ms,
        fade_in_ms=100,
        breath_ms=0,
        noise_floor_db=-24.0,  # Very high noise floor
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )

    detected = first_onset(wave, meta["sr"], mdx_cfg_default)

    write_preview_if_enabled(wave, meta["sr"], onset_ms, detected, "05-high-noise-floor", artifact_dir)
    assert_onset(detected, onset_ms, tol_ms=200, scenario="05-high-noise-floor")


def test_06_instrument_spike_before_onset(mdx_cfg_default, artifact_dir):
    """
    Scenario 6: Instrument-like transient spike (false positive guard).

    Short 30ms spike at t=1000ms before vocal onset at 1500ms.
    Validates min_voiced_duration filters out short bursts.
    """
    onset_ms = 1500
    spike_ms = 1000

    # Build main vocal
    wave, meta = synth.build_vocal_onset(
        duration_ms=6000,
        onset_ms=onset_ms,
        fade_in_ms=50,
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )

    # Add spike at 1000ms
    spike_start_sample = int(spike_ms / 1000.0 * meta["sr"])
    spike_duration_samples = int(30 / 1000.0 * meta["sr"])  # 30ms spike
    spike_end_sample = spike_start_sample + spike_duration_samples

    if spike_end_sample < len(wave):
        # Create short impulse
        spike_amplitude = 0.4
        wave[spike_start_sample:spike_end_sample] += spike_amplitude * np.sin(
            2 * np.pi * 440.0 * np.arange(spike_duration_samples) / meta["sr"]
        )

    detected = first_onset(wave, meta["sr"], mdx_cfg_default)

    write_preview_if_enabled(wave, meta["sr"], onset_ms, detected, "06-instrument-spike", artifact_dir)
    assert_onset(detected, onset_ms, tol_ms=150, scenario="06-instrument-spike")


def test_07_too_short_energy(mdx_cfg_default, artifact_dir):
    """
    Scenario 7: Too short energy (below min_voiced_duration).

    60ms voiced burst at onset, then silence.
    With min_voiced_duration_ms=100, should not detect (60ms < 100ms).
    """
    onset_ms = 1500
    burst_duration_ms = 60  # Well below min_voiced_duration (100ms)

    # Build short burst
    silence_before = synth.pad_silence(onset_ms, sr=44100)
    burst = synth.harmonic_tone(f0_hz=220.0, duration_ms=burst_duration_ms, sr=44100, harmonics=4, amp=0.8)
    silence_after = synth.pad_silence(2000, sr=44100)  # Pad with silence after
    wave = synth.mix_signals([silence_before, burst, silence_after])
    wave = synth.add_noise_floor(wave, level_db=-60.0, sr=44100)
    wave = synth.normalize_peak(wave, peak=0.9)

    detected = first_onset(wave, 44100, mdx_cfg_default)

    write_preview_if_enabled(wave, 44100, onset_ms, detected, "07-too-short-energy", artifact_dir)

    # Expect no detection
    assert detected is None, (
        f"07-too-short-energy: Expected no detection for {burst_duration_ms}ms burst "
        f"(min_voiced_duration={mdx_cfg_default.min_voiced_duration_ms}ms), "
        f"but got {detected:.1f}ms"
    )


def test_08_extremely_short_audio(mdx_cfg_default, artifact_dir):
    """
    Scenario 8: Extremely short audio (RMS empty guard).

    Audio shorter than frame_samples.
    Validates graceful handling with warning and None return.
    """
    # Create audio shorter than one frame (25ms at 44100 Hz = ~1102 samples)
    wave = np.zeros(500)  # Less than one frame
    sr = 44100

    detected = first_onset(wave, sr, mdx_cfg_default)

    # No visualization for this edge case (trivial)

    # Expect no detection
    assert detected is None, (
        f"08-extremely-short-audio: Expected no detection for {len(wave)} sample audio "
        f"(< frame_samples), but got {detected}"
    )


# ============================================================================
# Parameterized sensitivity tests (optional)
# ============================================================================


@pytest.mark.parametrize(
    "snr_threshold,abs_threshold,expected_tol_ms",
    [
        (4.0, 0.01, 50),  # Default
        (6.0, 0.01, 80),  # Higher SNR requirement
        (3.0, 0.01, 50),  # Lower SNR requirement
        (4.0, 0.02, 60),  # Higher absolute threshold
    ],
)
def test_09_sensitivity_sweep_abrupt(snr_threshold, abs_threshold, expected_tol_ms, artifact_dir):
    """
    Scenario 9: Sensitivity sweep on abrupt onset.

    Tests different threshold configurations on clean abrupt onset.
    """
    onset_ms = 1500
    wave, meta = synth.build_vocal_onset(
        duration_ms=6000,
        onset_ms=onset_ms,
        fade_in_ms=0,
        breath_ms=0,
        noise_floor_db=-60.0,
        f0_hz=220.0,
        harmonics=4,
        sr=44100,
    )

    # Custom config
    cfg = MdxConfig(onset_snr_threshold=snr_threshold, onset_abs_threshold=abs_threshold)

    detected = first_onset(wave, meta["sr"], cfg)

    scenario_name = f"09-sensitivity-snr{snr_threshold:.1f}-abs{abs_threshold:.3f}"
    write_preview_if_enabled(wave, meta["sr"], onset_ms, detected, scenario_name, artifact_dir)
    assert_onset(detected, onset_ms, tol_ms=expected_tol_ms, scenario=scenario_name)


# ============================================================================
# Onset candidates
# ============================================================================


def _activity(levels_and_durations, start_ms=0.0):
    """Detect activity in an envelope given as (rms_level, duration_ms) steps."""
    cfg = MdxConfig()
    rms_values = np.concatenate([np.full(int(ms / cfg.hop_duration_ms), level) for level, ms in levels_and_durations])
    return detect_vocal_activity(rms_values, start_ms, cfg)


def test_10_active_first_frame_is_onset_at_zero():
    """Vocals that are active from the first frame of the song start at a genuine 0 ms."""
    activity = _activity([(0.2, 3000), (0.0, 1000), (0.2, 2000)])
    assert activity.onsets_ms == [0.0, 4000.0]


def test_11_active_first_frame_of_later_region_is_no_onset():
    """Vocals active at the edge of a later region may have started before it."""
    activity = _activity([(0.2, 3000), (0.0, 1000), (0.2, 2000)], start_ms=24000.0)
    assert activity.onsets_ms == [28000.0]


def test_12_silent_stem_has_no_onset():
    activity = _activity([(0.001, 6000)])
    assert activity.onsets_ms == []
    assert not activity.active.any()


def test_13_vocals_in_noise_window_do_not_raise_threshold():
    """Fluctuating vocals in the initial window must not hide the phrases that follow."""
    activity = _activity([(0.05, 300), (0.4, 600), (0.05, 300), (0.0, 1000), (0.1, 1500), (0.0, 800), (0.1, 1500)])
    assert activity.onsets_ms == [0.0, 2200.0, 4500.0]


def test_14_short_pauses_do_not_start_new_onsets():
    activity = _activity([(0.0, 1000), (0.2, 500), (0.0, 100), (0.2, 500), (0.0, 400), (0.2, 500)])
    assert activity.onsets_ms == [1000.0, 2500.0]
