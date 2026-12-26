import logging
from model.song import SongStatus
import utils.audio as audio
import utils.usdx as usdx

from ui.mediaplayer.constants import AudioFileStatus

logger = logging.getLogger(__name__)


class UIManager:
    def __init__(self, config):
        self._config = config
        self._play_position = 0

    def setup(self, buttons, labels, waveform_widget):
        """Set up references to UI elements"""
        self.play_btn = buttons["play"]
        self.audio_btn = buttons["audio"]
        self.vocals_btn = buttons["vocals"]
        self.save_current_play_position_btn = buttons["save_position"]
        self.save_detected_gap_btn = buttons["save_detected"]
        self.keep_original_gap_btn = buttons["keep_original"]
        self.revert_btn = buttons["revert"]

        self.position_label = labels["position"]
        self.syllable_label = labels["syllable"]

        self.waveform_widget = waveform_widget

    def update_button_states(self, song, audio_status, is_media_loaded, is_playing):
        """Update all button states based on current conditions"""
        is_enabled = song is not None and not (song.status == SongStatus.PROCESSING)

        self.save_current_play_position_btn.setEnabled(is_enabled and self._play_position > 0)
        # A detected gap of 0 is a real result, a missing detection is None
        gap_info = song.gap_info if song else None
        has_detected_gap = gap_info is not None and gap_info.detected_gap is not None
        self.save_detected_gap_btn.setEnabled(is_enabled and has_detected_gap)
        self.save_detected_gap_btn.setToolTip(self._detected_gap_tooltip(gap_info))
        needs_review = song is not None and song.status == SongStatus.REVIEW
        self.waveform_widget.set_review_notice(self._detected_gap_tooltip(gap_info) if needs_review else "")
        self.keep_original_gap_btn.setEnabled(is_enabled)
        # Play button enabled when song selected and media file exists (not just when backend reports loaded)
        self.play_btn.setEnabled(is_enabled)
        self.vocals_btn.setEnabled(is_enabled)
        self.audio_btn.setEnabled(is_enabled)
        # Check if gap differs from original (with None safety for gap_info)
        has_changed_gap = (
            (is_enabled and song.gap_info and song.gap != song.gap_info.original_gap)
            if song
            else False
        )
        self.revert_btn.setEnabled(has_changed_gap)

        if song and song.gap_info:
            detected_gap_text = f"Save detected gap ({song.gap_info.detected_gap} ms)"
            self.save_detected_gap_btn.setText(f"  {detected_gap_text if has_detected_gap else 'No detected gap'}")
            self.keep_original_gap_btn.setText(f"  Keep current gap ({song.gap} ms)")
            self.revert_btn.setText(f"Revert gap ({song.gap_info.original_gap} ms)")
        else:
            self.save_detected_gap_btn.setText("  No detected gap")
            self.keep_original_gap_btn.setText("  Keep current gap (0 ms)")
            self.revert_btn.setText("Revert gap (0 ms)")

        self.audio_btn.setChecked(audio_status == AudioFileStatus.AUDIO)
        self.vocals_btn.setChecked(audio_status == AudioFileStatus.VOCALS)
        # Always show overlay when song is enabled (to show gap markers even when not playing)
        self.waveform_widget.overlay.setVisible(is_enabled)

    @staticmethod
    def _detected_gap_tooltip(gap_info) -> str:
        """Explain the proposal, or why there is none."""
        if gap_info is None or not gap_info.outcome_reason:
            return "Save AI-detected gap value (A)"
        if gap_info.detected_gap is None:
            return f"{gap_info.outcome_reason}. Please review manually."
        return f"Save AI-detected gap value (A). {gap_info.outcome_reason}."

    def set_playback_state(self, is_playing):
        """Update UI for play/pause state"""
        # Button is not checkable - only update text
        self.play_btn.setText("Stop" if is_playing else "Play")

    def update_position_label(self, position, is_media_loaded, is_playing):
        """Update the position label with the current playback position"""
        self._play_position = position

        # Show position if media is loaded, even if not playing (show 00:00:00.000 for new songs)
        if is_media_loaded or is_playing:
            playposition_text = audio.milliseconds_to_str(position, with_milliseconds=True)
            self.position_label.setText(playposition_text)
            self.save_current_play_position_btn.setText(f"  Save play position ({position} ms)")
        else:
            self.position_label.setText("")

    def update_syllable_label(self, position, song):
        """Update the syllable label with the current lyric"""
        if not song or song.status == SongStatus.PROCESSING:
            self.syllable_label.setText("")
            return

        # Notes may still be loading; bail out during that window
        if song.notes is None:
            self.syllable_label.setText("")
            return

        syllable = usdx.get_syllable(song.notes, position, song.bpm, song.gap)
        self.syllable_label.setText(syllable)

    def handle_multiple_selection(self, is_multiple):
        """Handle UI state for multiple song selection"""
        if is_multiple:
            self.position_label.setText("Player disabled (multiple songs selected)")
            self.syllable_label.setText("")
            self.waveform_widget.set_markers_visible(False)  # Hide markers when disabled
        else:
            self.position_label.setText("")
            self.waveform_widget.set_markers_visible(True)  # Restore markers
