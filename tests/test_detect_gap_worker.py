"""Tests for carrying the detection outcome through the worker."""

import asyncio

import pytest

from model.gap_info import GapInfoStatus
from test_utils.config_stub import ConfigStub
from test_utils.note_factory import create_note
from utils.providers.exceptions import DetectionFailedError
from utils.result_types import DetectGapResult, DetectionOutcome
from workers.detect_gap import DetectGapWorker, DetectGapWorkerOptions


@pytest.fixture
def run_worker(monkeypatch):
    """Run the worker with a fixed detection result or error and return the emitted result and options."""

    def _run(detection, original_gap=430, txt_file="song.txt", **options):
        received = []

        def fake_perform(options, _check_cancellation):
            received.append(options)
            if isinstance(detection, Exception):
                raise detection
            return detection

        monkeypatch.setattr("workers.detect_gap.detect_gap.perform", fake_perform)
        worker = DetectGapWorker(
            DetectGapWorkerOptions(
                audio_file="song.mp3",
                txt_file=txt_file,
                notes=options.get("notes", [create_note(beat, 5, 0) for beat in (4, 14, 24)]),
                bpm=150,
                original_gap=original_gap,
                duration_ms=1000,
                config=ConfigStub(gap_tolerance=400),
                tmp_path="/tmp",
            )
        )
        results = []
        worker.signals.finished.connect(results.append)
        asyncio.run(worker.run())
        assert len(results) == 1, "Worker did not emit finished signal"
        return results[0], received[0]

    return _run


def supported(gap):
    return DetectGapResult(DetectionOutcome.SUPPORTED, "Fits", gap, [], "vocals.mp3", alignment_confidence=0.8)


def test_passes_charted_phrases_to_detection(run_worker):
    _, options = run_worker(supported(430))
    assert options.chart.phrases == ((400.0, 900.0), (1400.0, 1900.0), (2400.0, 2900.0))


def test_loads_notes_missing_from_cached_song(run_worker, tmp_path):
    txt_file = tmp_path / "song.txt"
    lines = ["#TITLE:T", "#ARTIST:A", "#MP3:song.mp3", "#BPM:150", "#GAP:430", ": 4 5 0 a", ": 14 5 0 b", ": 24 5 0 c"]
    txt_file.write_text("\n".join(lines + ["E"]), encoding="utf-8")
    _, options = run_worker(supported(430), txt_file=str(txt_file), notes=None)
    assert options.chart.phrases == ((400.0, 900.0), (1400.0, 1900.0), (2400.0, 2900.0))


@pytest.mark.parametrize(
    "gap,diff,status",
    [(0, 430, GapInfoStatus.MISMATCH), (100, 330, GapInfoStatus.MATCH), (900, 470, GapInfoStatus.MISMATCH)],
)
def test_supported_alignment_is_compared_with_current_gap(run_worker, gap, diff, status):
    result, _ = run_worker(supported(gap))
    assert result.outcome == DetectionOutcome.SUPPORTED
    assert result.detected_gap == gap
    assert result.gap_diff == diff
    assert result.status == status
    assert result.alignment_confidence == 0.8


@pytest.mark.parametrize("outcome", [DetectionOutcome.UNCERTAIN, DetectionOutcome.NO_ONSET])
def test_missing_evidence_needs_review(run_worker, outcome):
    result, _ = run_worker(DetectGapResult(outcome, "Because", None, [], "vocals.mp3"), original_gap=0)
    assert result.outcome == outcome
    assert result.reason == "Because"
    assert result.detected_gap is None
    assert result.gap_diff is None
    assert result.status == GapInfoStatus.REVIEW


def test_failure_and_cancellation_have_no_outcome(run_worker):
    failed, _ = run_worker(DetectionFailedError("Decoding failed", provider_name="mdx"))
    assert failed.outcome is None
    assert failed.status == GapInfoStatus.ERROR

    cancelled, _ = run_worker(DetectionFailedError("Search cancelled by user", provider_name="mdx"))
    assert cancelled.outcome is None
    assert cancelled.status is None
    assert cancelled.error is None
