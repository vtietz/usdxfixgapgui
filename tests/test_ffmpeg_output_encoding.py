"""Tests for reading UTF-8 output of ffmpeg, which differs from the console code page on Windows."""

import shutil

import pytest

from utils.providers.mdx.audio_compat import get_audio_info_compat, load_audio_compat
from utils.waveform import create_waveform_image

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")

# The closing quote contains byte 0x9d, which cp1252 cannot decode. ffmpeg repeats the name in its error message.
NAME = "Missing \u201dSong\u201d.m4a"


def _load(path):
    with load_audio_compat(path):
        pass


@pytest.mark.parametrize("action", [_load, get_audio_info_compat], ids=["convert", "probe"])
def test_audio_errors_keep_ffmpeg_message(tmp_path, action):
    with pytest.raises(RuntimeError, match=NAME):
        action(str(tmp_path / NAME))


def test_waveform_error_keeps_ffmpeg_message(tmp_path):
    with pytest.raises(Exception, match=NAME):
        create_waveform_image(str(tmp_path / NAME), str(tmp_path / "waveform.png"), "gray")
