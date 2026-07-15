"""faster-whisper wrapper. Imported lazily so the model (and its download) is only
touched inside transcription workers, never in the API or tests."""

from pathlib import Path

_model = None


def _get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel

        from stampscribe.config import get_settings

        settings = get_settings()
        _model = WhisperModel(
            settings.whisper_model,
            device="cpu",
            compute_type=settings.whisper_compute_type,
        )
    return _model


def transcribe_file(path: Path) -> dict:
    """Transcribe one audio file; returns segments plus detected language."""
    segments_iter, info = _get_model().transcribe(str(path), vad_filter=True)
    segments = [
        {"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text} for s in segments_iter
    ]
    return {
        "language": info.language,
        "language_probability": round(info.language_probability, 3),
        "duration": round(info.duration, 3),
        "segments": segments,
    }
