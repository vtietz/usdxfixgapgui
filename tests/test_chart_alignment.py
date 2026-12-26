"""Tests for matching charted phrases with voice activity."""

import pytest

from test_utils.activity_factory import build_activity
from test_utils.note_factory import create_note
from utils.gap_detection.alignment import MAX_PHRASES, ChartAligner, ChartTiming
from utils.result_types import DetectionOutcome

# Irregular phrase lengths and rests, as (start_ms, end_ms) relative to the GAP
PHRASES = (
    (0.0, 1500.0),
    (2300.0, 4000.0),
    (5500.0, 6500.0),
    (7400.0, 9600.0),
    (11000.0, 12000.0),
    (13700.0, 15000.0),
)
TOLERANCE_MS = 400.0


def shifted(offset_ms, phrases=PHRASES):
    return [(start + offset_ms, end + offset_ms) for start, end in phrases]


def align(vocals, current_gap, phrases=PHRASES, radius_ms=12000.0):
    return ChartAligner(build_activity(vocals), ChartTiming(tuple(phrases))).align(current_gap, radius_ms, TOLERANCE_MS)


class TestChartTiming:
    # 150 BPM: one beat lasts 100 ms

    def test_groups_notes_by_charted_rests(self):
        notes = [create_note(0, 5, 0), create_note(6, 4, 0), create_note(14, 3, 0), create_note(19, 2, 0)]
        assert ChartTiming.from_notes(notes, 150).phrases == ((0.0, 1000.0), (1400.0, 2100.0))

    def test_includes_freestyle_and_rap(self):
        notes = [create_note(beat, 5, 0) for beat in (10, 20, 30, 40)]
        for note, note_type in zip(notes, ("F", "R", "G", "*")):
            note.NoteType = note_type
        timing = ChartTiming.from_notes(notes, 150)
        assert [start for start, _ in timing.phrases] == [1000.0, 2000.0, 3000.0, 4000.0]
        assert timing.first_start_ms == 1000.0

    def test_stops_where_beats_run_backwards(self):
        notes = [create_note(beat, 5, 0) for beat in (0, 20, 0, 40)]
        assert len(ChartTiming.from_notes(notes, 150).phrases) == 2

    def test_uses_opening_phrases_only(self):
        notes = [create_note(beat, 5, 0) for beat in range(0, 400, 20)]
        assert len(ChartTiming.from_notes(notes, 150).phrases) == MAX_PHRASES

    @pytest.mark.parametrize("bpm", [0, None])
    def test_without_bpm_there_is_no_timing(self, bpm):
        assert ChartTiming.from_notes([create_note(0, 5, 0)], bpm).phrases == ()


class TestSupportedAlignment:
    @pytest.mark.parametrize("current_gap", [0, 2500, 5000, 5300, 9000, 16000])
    def test_finds_gap_independent_of_hint(self, current_gap):
        result = align(shifted(5000), current_gap)
        assert result.outcome == DetectionOutcome.SUPPORTED
        assert result.gap_ms == pytest.approx(5000, abs=20)

    def test_true_onset_at_zero(self):
        result = align(PHRASES, current_gap=900)
        assert result.outcome == DetectionOutcome.SUPPORTED
        assert result.gap_ms == 0

    def test_first_charted_beat_after_zero(self):
        """The GAP is not the first onset if the chart starts later than beat 0."""
        result = align(shifted(5000), current_gap=4500, phrases=shifted(700))
        assert result.gap_ms == pytest.approx(4300, abs=20)

    def test_averages_inconsistent_singing(self):
        """A single late entry does not move the GAP of the remaining phrases."""
        vocals = shifted(5000)
        vocals[0] = (5250.0, 6500.0)
        assert align(vocals, current_gap=7000).gap_ms == pytest.approx(5000, abs=40)

    def test_spoken_intro_before_charted_vocals(self):
        """An uncharted intro is an earlier onset, but no phrase pattern supports it."""
        result = align([(1000.0, 2600.0), (3100.0, 3600.0)] + shifted(8000), current_gap=1000)
        assert result.gap_ms == pytest.approx(8000, abs=20)

    def test_missed_first_phrase(self):
        """Later phrases carry the alignment if the first one is too quiet to detect."""
        result = align(shifted(5000)[1:], current_gap=7300)
        assert result.gap_ms == pytest.approx(5000, abs=20)

    def test_keeps_current_gap_when_periodic_alignments_tie(self):
        """Equally spaced phrases fit at several shifts. The current one wins if it is among them."""
        periodic = [(i * 2000.0, i * 2000.0 + 1000.0) for i in range(8)]
        vocals = [(i * 2000.0, i * 2000.0 + 1000.0) for i in range(20)]
        result = align(vocals, current_gap=4000, phrases=periodic)
        assert result.outcome == DetectionOutcome.SUPPORTED
        assert result.gap_ms == pytest.approx(4000, abs=20)

    def test_negative_gap(self):
        """The GAP is negative if the vocals start earlier in the recording than the first charted beat."""
        result = align(shifted(200), current_gap=0, phrases=shifted(800))
        assert result.outcome == DetectionOutcome.SUPPORTED
        assert result.gap_ms == pytest.approx(-600, abs=20)

    def test_negative_current_gap(self):
        result = align(shifted(200), current_gap=-600, phrases=shifted(800))
        assert result.gap_ms == pytest.approx(-600, abs=20)


class TestUnsupportedAlignment:
    def test_no_onset(self):
        result = align([], current_gap=5000)
        assert result.outcome == DetectionOutcome.NO_ONSET
        assert result.gap_ms is None
        assert result.reason

    def test_competing_offsets(self):
        """Equally spaced phrases cannot tell which repetition is the first."""
        periodic = [(i * 2000.0, i * 2000.0 + 1000.0) for i in range(8)]
        vocals = [(i * 2000.0, i * 2000.0 + 1000.0) for i in range(20)]
        result = align(vocals, current_gap=5000, phrases=periodic)
        assert result.outcome == DetectionOutcome.UNCERTAIN
        assert result.gap_ms is None

    def test_single_phrase_match(self):
        """One matching onset is no evidence for a shift."""
        result = align([(8000.0, 9500.0)], current_gap=5000)
        assert result.outcome == DetectionOutcome.UNCERTAIN
        assert result.gap_ms is None

    def test_chart_with_too_few_phrases(self):
        result = align(shifted(5000), current_gap=5000, phrases=PHRASES[:2])
        assert result.outcome == DetectionOutcome.UNCERTAIN

    def test_shift_outside_radius_is_not_offered(self):
        result = align(shifted(20000), current_gap=1000, radius_ms=12000.0)
        assert result.gap_ms is None

    def test_shift_centered_outside_radius_is_not_offered(self):
        """Single onsets within the radius do not justify a GAP beyond it."""
        vocals = shifted(6160)
        vocals[0] = (5950.0, 7660.0)
        assert align(vocals, current_gap=5000, radius_ms=1000.0).gap_ms is None
        assert align(vocals, current_gap=5000, radius_ms=2000.0).gap_ms == pytest.approx(6160, abs=40)

    def test_one_onset_supports_one_phrase_only(self):
        """Two short phrases around one onset are not two matches."""
        phrases = ((0.0, 100.0), (400.0, 500.0), (3000.0, 4500.0))
        vocals = [(5200.0, 5700.0), (8000.0, 9500.0)]
        result = align(vocals, current_gap=5000, phrases=phrases)
        assert result.outcome == DetectionOutcome.UNCERTAIN
        assert result.gap_ms is None
