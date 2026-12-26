"""Tests for showing a genuine zero detection and a missing one."""

from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from model.gap_info import GapInfo, GapInfoStatus
from model.song import Song
from ui.mediaplayer.constants import AudioFileStatus
from ui.mediaplayer.gap_marker_colors import DETECTED_GAP_COLOR
from ui.mediaplayer.ui_manager import UIManager
from ui.mediaplayer.waveform_widget import WaveformWidget
from ui.songlist.columns.strategies import DetectedGapColumn, DiffColumn


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def player(qapp):
    """UI manager with real buttons and waveform widget."""
    manager = UIManager(Mock())
    names = ["play", "audio", "vocals", "save_position", "save_detected", "keep_original", "revert"]
    widget = WaveformWidget()
    widget.overlay.resize(400, 60)
    widget.duration_ms = 10000
    manager.setup({n: QPushButton() for n in names}, {"position": QLabel(), "syllable": QLabel()}, widget)
    yield manager
    widget.deleteLater()


def make_song(detected_gap, status, reason):
    song = Song("song.txt")
    song.gap = 500
    song.gap_info = GapInfo()
    song.gap_info.detected_gap = detected_gap
    song.gap_info.diff = None if detected_gap is None else abs(500 - detected_gap)
    song.gap_info.outcome_reason = reason
    song.gap_info.status = status
    return song


def show(player, song):
    player.update_button_states(song, AudioFileStatus.AUDIO, True, False)
    player.waveform_widget.set_gap_markers(song.gap, song.gap_info.detected_gap)


def marker_drawn_at_zero(widget):
    widget.set_markers_visible(True)
    widget.currentPosition = 0.5
    image = widget.overlay.grab().toImage()
    return image.pixelColor(0, 40).rgb() == DETECTED_GAP_COLOR.rgb()


def test_genuine_zero_is_offered_and_marked(player):
    song = make_song(0, GapInfoStatus.MISMATCH, "6 of 8 opening phrases match the vocals")
    show(player, song)

    assert player.save_detected_gap_btn.isEnabled()
    assert "0 ms" in player.save_detected_gap_btn.text()
    assert player.waveform_widget.review_notice == ""
    assert marker_drawn_at_zero(player.waveform_widget)
    assert DetectedGapColumn().format_display(song, None) == "0"
    assert DiffColumn().format_display(song, None) == "500"


def test_miss_shows_reason_without_marker(player):
    song = make_song(None, GapInfoStatus.REVIEW, "No usable vocal onset found")
    show(player, song)

    assert not player.save_detected_gap_btn.isEnabled()
    assert "0 ms" not in player.save_detected_gap_btn.text()
    assert "No usable vocal onset found" in player.save_detected_gap_btn.toolTip()
    assert "No usable vocal onset found" in player.waveform_widget.review_notice
    assert player.keep_original_gap_btn.isEnabled(), "Manual review stays available"
    assert not marker_drawn_at_zero(player.waveform_widget)
    assert DetectedGapColumn().format_display(song, None) == ""
    assert DiffColumn().format_display(song, None) == ""


def test_notice_disappears_after_manual_decision(player):
    song = make_song(None, GapInfoStatus.REVIEW, "No usable vocal onset found")
    show(player, song)
    song.gap_info.status = GapInfoStatus.SOLVED
    show(player, song)
    assert player.waveform_widget.review_notice == ""
