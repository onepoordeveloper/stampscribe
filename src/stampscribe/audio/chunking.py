"""Silence-aware chunk planning.

Pure logic — no I/O — so boundary behavior is fully unit-testable. Long files are
split at detected silences near a target length, hard-cut at a max length only
when speech never pauses.
"""

import re
from dataclasses import dataclass

_SILENCE_START = re.compile(r"silence_start:\s*(\d+(?:\.\d+)?)")
_SILENCE_END = re.compile(r"silence_end:\s*(\d+(?:\.\d+)?)")


@dataclass(frozen=True)
class Chunk:
    index: int
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def parse_silences(ffmpeg_stderr: str) -> list[float]:
    """Extract silence midpoints (the natural cut positions) from silencedetect output."""
    starts = [float(m) for m in _SILENCE_START.findall(ffmpeg_stderr)]
    ends = [float(m) for m in _SILENCE_END.findall(ffmpeg_stderr)]
    return [(s + e) / 2 for s, e in zip(starts, ends, strict=False)]


def plan_chunks(
    duration: float,
    silence_points: list[float],
    target: float = 300.0,
    max_len: float = 600.0,
    min_len: float = 30.0,
) -> list[Chunk]:
    """Split [0, duration] into chunks cut at silences closest to `target` length.

    Each cut lands on the silence point nearest `cursor + target` within the window
    [cursor + min_len, cursor + max_len]; with no silence in the window, a hard cut
    at max_len. The final piece is merged into one chunk when the remainder fits.
    """
    if duration <= 0:
        return []
    if duration <= max_len:
        return [Chunk(0, 0.0, duration)]

    points = sorted(p for p in silence_points if 0 < p < duration)
    boundaries: list[float] = [0.0]
    cursor = 0.0

    while duration - cursor > max_len:
        window = [p for p in points if cursor + min_len <= p <= cursor + max_len]
        ideal = cursor + target
        cut_at = min(window, key=lambda p: abs(p - ideal)) if window else cursor + max_len
        boundaries.append(cut_at)
        cursor = cut_at

    boundaries.append(duration)
    return [
        Chunk(i, start, end)
        for i, (start, end) in enumerate(zip(boundaries, boundaries[1:], strict=False))
    ]
