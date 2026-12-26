from typing import List
from model.usdx_file import Note


def get_syllaby_at_position(notes: List[Note], position: int):
    for note in notes:
        if note.StartBeat == position:
            return note.Text
    return None


def get_syllable(notes: List[Note], position_ms: int, bpm: float, gap: int, is_relative=False):
    """
    Finds the current syllable being sung at a given position in the song,
    considering Ultrastar's quarter note interpretation.

    :param notes: The list of notes parsed from the file.
    :param position_ms: Current position in ms.
    :param bpm: Song BPM (quarter notes per minute).
    :param gap: Initial gap before the song starts, in ms.
    :param is_relative: If True, timing is relative to the gap.
    :return: The syllable (note text) at the current position, or None if no syllable is active.
    """
    if not notes or not bpm or bpm <= 0:
        return None

    # Convert BPM to beats per millisecond, accounting for Ultrastar's quarter note interpretation.
    beats_per_ms = (bpm / 60 / 1000) * 4

    # Convert the current position in milliseconds to beats
    position_beats = (position_ms - gap) * beats_per_ms if not is_relative else (position_ms * beats_per_ms)

    for note in notes:
        # Guard against malformed notes
        if note.StartBeat is None or note.Length is None:
            continue
        start_beat = int(note.StartBeat)
        end_beat = start_beat + int(note.Length)

        if start_beat <= position_beats < end_beat:
            return note.Text  # Return the text of the current syllable

    # If no note matches the current position
    return None
