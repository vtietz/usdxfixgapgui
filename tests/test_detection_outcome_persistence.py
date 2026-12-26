"""Tests for saving detection outcomes and reading results saved before they existed."""

import asyncio
import json
import pickle

import pytest

from model.gap_info import GapInfo, GapInfoStatus
from model.song import Song, SongStatus
from services.gap_info_service import GapInfoService
from utils.result_types import DetectionOutcome


@pytest.fixture
def info_file(tmp_path):
    return str(tmp_path / "usdxfixgap.info")


def load(info_file):
    song = Song("song.txt")
    song.gap_info = GapInfo(info_file, "song.txt")
    asyncio.run(GapInfoService.load(song.gap_info))
    return song


def load_legacy(info_file, **entry):
    with open(info_file, "w", encoding="utf-8") as file:
        json.dump({"version": 2, "entries": {"song.txt": entry}}, file)
    return load(info_file)


def test_genuine_zero_and_miss_stay_distinct(info_file):
    saved = GapInfo(info_file, "song.txt")
    saved.detection_outcome = DetectionOutcome.SUPPORTED
    saved.detected_gap, saved.detected_gap_ms, saved.diff = 0, 0.0, 0
    saved.alignment_confidence = 0.7
    saved.status = GapInfoStatus.MATCH
    assert asyncio.run(GapInfoService.save(saved))

    song = load(info_file)
    assert song.status == SongStatus.MATCH
    assert (song.gap_info.detected_gap, song.gap_info.detected_gap_ms, song.gap_info.diff) == (0, 0.0, 0)
    assert song.gap_info.detection_outcome == DetectionOutcome.SUPPORTED
    assert song.gap_info.alignment_confidence == 0.7

    saved.detection_outcome = DetectionOutcome.NO_ONSET
    saved.outcome_reason = "No usable vocal onset found"
    saved.detected_gap = saved.detected_gap_ms = saved.diff = None
    saved.status = GapInfoStatus.REVIEW
    assert asyncio.run(GapInfoService.save(saved))

    song = load(info_file)
    assert song.status == SongStatus.REVIEW
    assert song.gap_info.detected_gap is None
    assert song.gap_info.detection_outcome == DetectionOutcome.NO_ONSET
    assert song.status_text == "REVIEW: No usable vocal onset found"


@pytest.mark.parametrize("raw", [{}, {"detected_gap_ms": 0.0}])
@pytest.mark.parametrize("status", ["MATCH", "MISMATCH"])
def test_legacy_zero_has_to_be_detected_again(info_file, status, raw):
    song = load_legacy(info_file, status=status, original_gap=300, detected_gap=0, diff=300, **raw)
    assert song.gap_info.detected_gap is None
    assert song.gap_info.diff is None
    assert song.status == SongStatus.NOT_PROCESSED


def test_legacy_miss_with_beat_offset_is_recognized(info_file):
    """The old detector subtracted the first beat from a missed onset, the raw onset reveals the miss."""
    song = load_legacy(info_file, status="MISMATCH", original_gap=300, detected_gap=-800, detected_gap_ms=0.0)
    assert song.gap_info.detected_gap is None
    assert song.status == SongStatus.NOT_PROCESSED


@pytest.mark.parametrize("status", ["SOLVED", "UPDATED"])
def test_legacy_zero_keeps_user_decision(info_file, status):
    song = load_legacy(info_file, status=status, original_gap=300, detected_gap=0, updated_gap=500)
    assert song.gap_info.detected_gap is None
    assert song.gap_info.updated_gap == 500
    assert song.status == SongStatus[status]


def test_unambiguous_legacy_result_is_read_normally(info_file):
    song = load_legacy(info_file, status="MISMATCH", original_gap=300, detected_gap=0, detected_gap_ms=250.0, diff=300)
    assert song.gap_info.detected_gap == 0
    assert song.gap_info.diff == 300
    assert song.status == SongStatus.MISMATCH


@pytest.mark.parametrize(
    "detected_gap,status,expected",
    [(0, "MATCH", "NOT_PROCESSED"), (0, "SOLVED", "SOLVED"), (900, "MATCH", "MATCH")],
)
def test_cached_song_from_before_outcomes(detected_gap, status, expected):
    """Songs come from the pickled cache first, which has to apply the same rules."""
    song = Song("song.txt")
    song.gap_info = GapInfo("usdxfixgap.info", "song.txt")
    song.gap_info.detected_gap = detected_gap
    song.gap_info.status = GapInfoStatus[status]
    for attribute in ("detection_outcome", "outcome_reason", "alignment_confidence"):
        delattr(song.gap_info, attribute)

    restored = pickle.loads(pickle.dumps(song))

    assert restored.status == SongStatus[expected]
    assert restored.gap_info.status == GapInfoStatus[expected]
    assert restored.gap_info.detected_gap == (detected_gap or None)
    assert restored.gap_info.outcome_reason is None
    assert restored.gap_info.owner is restored
