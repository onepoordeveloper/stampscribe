"""Merge per-chunk transcription results into one transcript.

Pure logic — the correctness-critical timestamp offset math lives here, isolated
from all I/O so it can be exhaustively unit-tested.

Chunk result shape (produced by the transcribe_chunk task):
  {"index": int, "offset": float, "duration": float,
   "language": str, "language_probability": float,
   "segments": [{"start": float, "end": float, "text": str}]}
"""

from collections import defaultdict


def merge_chunk_results(chunks: list[dict]) -> dict:
    if not chunks:
        return {"language": None, "duration": 0.0, "text": "", "segments": []}

    ordered = sorted(chunks, key=lambda c: c["index"])

    segments = []
    for chunk in ordered:
        offset = chunk["offset"]
        for seg in chunk["segments"]:
            segments.append(
                {
                    "id": len(segments),
                    "start": round(offset + seg["start"], 3),
                    "end": round(offset + seg["end"], 3),
                    "text": seg["text"].strip(),
                }
            )

    return {
        "language": _dominant_language(ordered),
        "duration": round(ordered[-1]["offset"] + ordered[-1]["duration"], 3),
        "text": " ".join(s["text"] for s in segments if s["text"]),
        "segments": segments,
    }


def _dominant_language(chunks: list[dict]) -> str | None:
    """Language auto-detection runs per chunk; pick the duration-weighted winner."""
    weights: dict[str, float] = defaultdict(float)
    for chunk in chunks:
        language = chunk.get("language")
        if language:
            weights[language] += chunk.get("duration", 0.0) or 1.0
    if not weights:
        return None
    return max(weights, key=weights.get)
