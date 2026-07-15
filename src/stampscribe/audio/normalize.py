"""ffmpeg-based media handling: format normalization, duration probing, chunk cutting."""

import subprocess
from pathlib import Path

FFMPEG_TIMEOUT = 600


class AudioError(Exception):
    """Input is not decodable audio, or ffmpeg failed."""


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise AudioError(f"{cmd[0]} timed out") from exc


def normalize(src: Path, dest: Path) -> None:
    """Convert any input format to 16 kHz mono PCM WAV (what Whisper expects)."""
    result = _run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(dest),
        ]
    )
    if result.returncode != 0 or not dest.exists():
        raise AudioError(f"ffmpeg failed to decode input: {result.stderr[-500:]}")


def probe_duration(path: Path) -> float:
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    )
    try:
        return float(result.stdout.strip())
    except ValueError as exc:
        raise AudioError(f"could not probe duration: {result.stderr[-500:]}") from exc


def cut(src: Path, dest: Path, start: float, end: float) -> None:
    result = _run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-ss",
            f"{start:.3f}",
            "-to",
            f"{end:.3f}",
            "-c",
            "copy",
            str(dest),
        ]
    )
    if result.returncode != 0 or not dest.exists():
        raise AudioError(f"ffmpeg failed to cut chunk: {result.stderr[-500:]}")


def detect_silences(path: Path, noise_db: float = -35.0, min_silence: float = 0.5) -> str:
    """Run ffmpeg silencedetect; returns raw stderr for parsing (see chunking.parse_silences)."""
    result = _run(
        [
            "ffmpeg",
            "-i",
            str(path),
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_silence}",
            "-f",
            "null",
            "-",
        ]
    )
    return result.stderr
