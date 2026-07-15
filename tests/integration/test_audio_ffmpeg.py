"""Exercises the real ffmpeg wrappers against generated audio. Skipped when ffmpeg
is not installed (CI installs it)."""

import shutil
import subprocess

import pytest

from stampscribe.audio import normalize

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg not installed",
)


@pytest.fixture(scope="module")
def tone_mp3(tmp_path_factory):
    """3 seconds of tone, 1 second of silence, 3 seconds of tone — as mp3."""
    path = tmp_path_factory.mktemp("audio") / "tone.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono:d=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-filter_complex",
            "[0][1][2]concat=n=3:v=0:a=1",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def test_normalize_converts_any_format_to_16k_mono_wav(tone_mp3, tmp_path):
    wav = tmp_path / "out.wav"
    normalize.normalize(tone_mp3, wav)
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=sample_rate,channels",
            "-of",
            "csv=p=0",
            str(wav),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert probe.stdout.strip() == "16000,1"


def test_probe_duration(tone_mp3):
    assert normalize.probe_duration(tone_mp3) == pytest.approx(7.0, abs=0.5)


def test_detect_silences_finds_the_gap(tone_mp3, tmp_path):
    wav = tmp_path / "out.wav"
    normalize.normalize(tone_mp3, wav)
    from stampscribe.audio.chunking import parse_silences

    midpoints = parse_silences(normalize.detect_silences(wav))
    assert len(midpoints) >= 1
    assert any(3.0 < m < 4.5 for m in midpoints)


def test_cut_extracts_a_piece(tone_mp3, tmp_path):
    wav, piece = tmp_path / "out.wav", tmp_path / "piece.wav"
    normalize.normalize(tone_mp3, wav)
    normalize.cut(wav, piece, 1.0, 3.0)
    assert normalize.probe_duration(piece) == pytest.approx(2.0, abs=0.2)


def test_garbage_input_raises_audio_error(tmp_path):
    bad = tmp_path / "fake.mp3"
    bad.write_bytes(b"this is not audio at all")
    with pytest.raises(normalize.AudioError):
        normalize.normalize(bad, tmp_path / "out.wav")
