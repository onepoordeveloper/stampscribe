"""End-to-end pipeline test: preprocess → transcribe chunks → finalize.

Celery runs in eager mode so .delay() executes inline, driving the real task code
through the whole fan-out/fan-in flow. ffmpeg and the Whisper model are replaced
with fakes; Redis and object storage are in-memory.
"""

import fakeredis
import pytest

import stampscribe.audio.normalize as normalize_mod
import stampscribe.worker.tasks as tasks_mod
from stampscribe.jobs.models import JobStatus
from stampscribe.jobs.store import JobStore
from stampscribe.storage import object_store as keys
from tests.fakes import InMemoryObjectStore

JOB_ID = "testjob"
# One silence at 300s in a 700s file → chunks (0, 300) and (300, 700).
SILENCE_STDERR = "[silencedetect] silence_start: 299.5\n[silencedetect] silence_end: 300.5\n"


@pytest.fixture
def env(monkeypatch):
    tasks_mod.celery_app.conf.task_always_eager = True
    tasks_mod.celery_app.conf.task_eager_propagates = True

    store = JobStore(fakeredis.FakeRedis(), ttl_seconds=3600)
    objects = InMemoryObjectStore()
    monkeypatch.setattr(tasks_mod, "get_store", lambda: store)
    monkeypatch.setattr(tasks_mod, "get_objects", lambda: objects)

    monkeypatch.setattr(normalize_mod, "normalize", lambda src, dest: dest.write_bytes(b"wav"))
    monkeypatch.setattr(normalize_mod, "probe_duration", lambda path: 700.0)
    monkeypatch.setattr(normalize_mod, "detect_silences", lambda path, **kw: SILENCE_STDERR)
    monkeypatch.setattr(
        normalize_mod, "cut", lambda src, dest, start, end: dest.write_bytes(b"chunk")
    )

    def fake_transcribe(path):
        return {
            "language": "en",
            "language_probability": 0.98,
            "duration": 300.0,
            "segments": [{"start": 1.0, "end": 4.0, "text": " hello from a chunk"}],
        }

    monkeypatch.setattr("stampscribe.worker.engine.transcribe_file", fake_transcribe)

    store.create(JOB_ID, "meeting.mp3")
    objects.blobs[keys.original_key(JOB_ID, ".mp3")] = b"fake-original"
    return store, objects


class TestFullPipeline:
    def test_upload_to_completed_transcript(self, env):
        store, objects = env
        tasks_mod.preprocess.delay(JOB_ID, ".mp3")

        job = store.get(JOB_ID)
        assert job["status"] == JobStatus.COMPLETED
        assert job["language"] == "en"
        assert job["chunks_total"] == "2"

        transcript = objects.get_json(keys.transcript_key(JOB_ID))
        assert transcript["language"] == "en"
        assert len(transcript["segments"]) == 2
        # Second chunk starts at 300s; its segment must be offset into absolute time.
        assert transcript["segments"][0]["start"] == 1.0
        assert transcript["segments"][1]["start"] == 301.0
        assert transcript["text"] == "hello from a chunk hello from a chunk"

    def test_undecodable_audio_fails_job_without_retry_storm(self, env, monkeypatch):
        store, _ = env

        def broken(src, dest):
            raise normalize_mod.AudioError("not an audio file")

        monkeypatch.setattr(normalize_mod, "normalize", broken)

        tasks_mod.preprocess.delay(JOB_ID, ".mp3")

        job = store.get(JOB_ID)
        assert job["status"] == JobStatus.FAILED
        assert "invalid audio" in job["error"]

    def test_too_long_audio_is_rejected(self, env, monkeypatch):
        store, _ = env
        monkeypatch.setattr(normalize_mod, "probe_duration", lambda path: 3 * 3600.0)

        tasks_mod.preprocess.delay(JOB_ID, ".mp3")

        job = store.get(JOB_ID)
        assert job["status"] == JobStatus.FAILED
        assert "exceeds max" in job["error"]

    def test_redelivered_chunk_task_skips_work_and_is_harmless(self, env):
        store, objects = env
        tasks_mod.preprocess.delay(JOB_ID, ".mp3")
        assert store.get(JOB_ID)["status"] == JobStatus.COMPLETED

        # Simulate at-least-once delivery: the same chunk task fires again.
        tasks_mod.transcribe_chunk.delay(JOB_ID, 0, 0.0)

        job = store.get(JOB_ID)
        assert job["status"] == JobStatus.COMPLETED
        assert len(objects.get_json(keys.transcript_key(JOB_ID))["segments"]) == 2
