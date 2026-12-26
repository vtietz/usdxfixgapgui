# Gap Detection Tests

**Coverage**: Energy detection, region scanning, chart alignment, pipeline integration
**Test Files**: `tests/gap_scenarios/test_tier*.py`, `tests/test_chart_alignment.py`

---

## Running Tests

```bash
# All gap detection tests
.\run.bat test tests/gap_scenarios/ -v

# With visual artifacts (generates PNG images)
.\run.bat test --docs

# Specific test suites
.\run.bat test tests/gap_scenarios/test_tier1_detection_energy.py -v
.\run.bat test tests/gap_scenarios/test_tier2_vocal_scanner.py -v
.\run.bat test tests/gap_scenarios/test_tier3_pipeline_perform.py -v
```

### Testing with Custom Detection Parameters

To experiment with different detection parameter values, simply create a custom config file:

**1. Create `tests/custom_config.ini`** (this file is gitignored):
```ini
[mdx]
onset_snr_threshold = 6.0
onset_abs_threshold = 0.015
min_voiced_duration_ms = 200
# ... other MDX parameters as needed
```

**2. Run tests** - they will **automatically** use your custom parameters:
```bash
.\run.bat test tests/gap_scenarios/
```

**That's it!** No code changes needed. The test fixtures automatically detect `tests/custom_config.ini` and load it. When the file is removed, tests revert to hard-coded defaults.

**Use cases:**
- Tune detection for very quiet intros
- Test aggressive thresholds for gradual fade-ins
- Validate settings before applying to production config.ini

**Note:** This is for **local experimentation only**. Standard tests (without custom_config.ini) use hard-coded values for consistency and CI/CD predictability.

---

## Test Suite Structure

### Level 1: Energy-Based Onset Detection
**Target**: [`detect_vocal_activity()`](../../src/utils/providers/mdx/detection.py)
**Scope**: Pure energy-based detection logic on synthetic vocals
**Execution**: ~1-2 seconds

#### Detection Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `frame_duration_ms` | 25 ms | RMS analysis frame size |
| `hop_duration_ms` | 20 ms | RMS hop size |
| `noise_floor_duration_ms` | 300 ms | Noise floor estimation window (reduced to avoid including early vocals) |
| `onset_snr_threshold` | 2.5 σ | SNR threshold above noise (reduced for early quiet vocals) |
| `onset_abs_threshold` | 0.008 | Absolute RMS threshold (reduced for sensitivity) |
| `min_voiced_duration_ms` | 100 ms | Minimum sustained duration (reduced to catch earlier onsets) |

**Threshold Logic**: `max(SNR_threshold, absolute_threshold)`

#### Scenarios

| # | Scenario | Ground Truth | Tolerance | Image |
|---|----------|--------------|-----------|-------|
| 1 | Abrupt onset | 1500 ms | ±50 ms | ![](tier1/01-abrupt-onset.png) |
| 2 | Gradual fade-in (1000ms) | 1500 ms | ±200 ms | ![](tier1/02-gradual-fade-in.png) |
| 2b | Very gradual fade-in (2000ms) | 2000 ms | ±300 ms | ![](tier1/02b-very-gradual-fade-in.png) |
| 3 | Breathy start (300ms preroll) | 1500 ms | ±150 ms | ![](tier1/03-breathy-start.png) |
| 4 | Quiet vocals (low SNR) | 1500 ms | ±250 ms | ![](tier1/04-quiet-vocals.png) |
| 4b | Early quiet vocals + later louder (Britney scenario) | 500 ms | ±400 ms | ![](tier1/04b-normal-early-vocals.png) |
| 4b | Quiet phrase before a louder one, default thresholds | 500 ms | ±200 ms | ![](tier1/04b-default-quiet-before-loud.png) |
| 5 | High noise floor (-24dB) | 1500 ms | ±200 ms | ![](tier1/05-high-noise-floor.png) |
| 6 | Instrument spike (false positive guard) | 1500 ms | ±150 ms | ![](tier1/06-instrument-spike.png) |
| 7 | Too short energy (<300ms) | N/A | No detection | ![](tier1/07-too-short-energy.png) |
| 8 | Extremely short audio (<25ms) | N/A | No detection | — |
| 9 | Sensitivity sweep (4 variants) | 1500 ms | Varies | Multiple |

**Key Validations**:
- ✅ Threshold crossing detection
- ✅ Sustained minimum duration requirement
- ✅ Active first frame, quiet phrase before a louder one, silent stem
- ✅ False-positive rejection (short bursts)
- ✅ Combined SNR + absolute threshold logic
- ✅ Graceful handling of edge cases

---

### Level 2: Region Scanning and Chart Alignment

**Region scanning** (`test_tier2_vocal_scanner.py`) covers [`VocalScanner`](../../src/utils/providers/mdx/vocal_scanner.py) with real file I/O. Test audio is a stereo WAV with the mixture on the left and the isolated vocals on the right. The stub separator returns the right channel without running Demucs. The tests check source-relative onsets across sections and sample rates, reuse of separated audio, clamping, and cancellation.

**Chart alignment** (`tests/test_chart_alignment.py`) covers [`ChartAligner`](../../src/utils/gap_detection/alignment.py) with synthetic voice activity and irregular phrases. The tests check independence from the current GAP, a genuine onset at 0 ms, uncharted intros, a missed first phrase, competing offsets, and single-phrase evidence.

---

### Level 3: Pipeline Integration
**Target**: [`perform()`](../../src/utils/gap_detection/pipeline.py)
**Scope**: End-to-end pipeline with stubbed provider
**Execution**: ~3.3 seconds

#### Test Infrastructure

**StubProvider** (`tests/test_utils/provider_stub.py`):
- Implements `IDetectionProvider` interface
- `get_vocals_file()`: Extracts right channel as vocals
- `detect_vocal_activity()`: Returns activity for the configured phrases
- `compute_confidence()`: Returns fixed value
- Call tracking for verification

**ConfigStub** (`tests/test_utils/config_stub.py`):
- Minimal Config duck-type for testing without full config system
- Defaults pulled from `MdxConfig` dataclass (single source of truth)
- Fields: `tmp_root`, `method`, detection times, MDX settings
- Supports test-specific overrides while maintaining default consistency

#### Scenarios

| # | Test | Setup | Validates | Image |
|---|------|-------|-----------|-------|
| 1 | Exact match | Onset=5000ms, gap=5000ms | Accuracy ±50ms, confidence | ![](tier3/01-exact-match.png) |
| 2 | No vocals | Silent stem | Reports a missing onset, not gap=0 | — |
| 3 | Confidence propagation | Low confidence (0.35) | Value flows through | — |
| 4 | Existing vocals respected | Pre-existing file, overwrite=False | Skips re-extraction | — |
| 5 | Provider reuse | Multiple steps | Same instance used | — |
| 6 | Large offset | Onset=20000ms (in 30s window) | Late gap detection | — |
| 7 | Failure handling | Provider raises error | Exception propagates | — |

**Key Validations**:
- ✅ Provider reuse across get_vocals/detect_vocal_activity/compute_confidence
- ✅ Vocals file caching (overwrite=False)
- ✅ Confidence propagation end-to-end
- ✅ Error handling (no silent failures)
- ✅ Monkeypatch strategy at usage site

---

## Visual Artifacts

Generated with `.\run.bat test --docs`:

```
docs/gap-tests/
├── tier1/           # Energy detection waveforms (14 images)
│   ├── 01-abrupt-onset.png
│   ├── 02-gradual-fade-in.png
│   ├── 02b-very-gradual-fade-in.png
│   ├── 03-breathy-start.png
│   ├── 04-quiet-vocals.png
│   ├── 04b-*.png (2 images)
│   ├── 05-high-noise-floor.png
│   ├── 06-instrument-spike.png
│   ├── 07-too-short-energy.png
│   └── 09-sensitivity-*.png (4 variants)
└── tier3/           # Pipeline overview plot
    └── 01-exact-match.png
```

**Image Format**: Blue waveform + RMS overlay (red), truth onset (green dashed), detected onset (blue solid), delta error in legend

---

## Test Architecture

**Benefits**:
- **Speed**: No Demucs loading (~100x faster than real separation)
- **Determinism**: Ground truth = right channel (no model variance)
- **Isolation**: Tests logic without separation quality concerns
- **CI-Friendly**: No GPU required, runs in seconds

---

## Environment Variables

- `GAP_WRITE_DOCS=1` - Generate all test artifacts (tier1 and tier3 images)

Set automatically with `.\run.bat test --docs`

---

## Related Documentation

- [MDX Detection Code](../../src/utils/providers/mdx/detection.py)
- [Vocal Scanner](../../src/utils/providers/mdx/vocal_scanner.py)
- [Chart Alignment](../../src/utils/gap_detection/alignment.py)
- [Gap Detection Pipeline](../../src/utils/gap_detection/pipeline.py)
- [Configuration Reference - MDX Detection Tuning](../configuration.md#mdx-detection-tuning)
- [Architecture Overview](../architecture.md)
