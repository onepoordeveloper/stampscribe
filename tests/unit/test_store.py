import fakeredis
import pytest

from stampscribe.jobs.models import JobStatus
from stampscribe.jobs.store import JobNotFound, JobStore


@pytest.fixture
def store():
    return JobStore(fakeredis.FakeRedis(), ttl_seconds=3600)


class TestJobLifecycle:
    def test_create_then_get(self, store):
        store.create("j1", "audio.mp3")
        job = store.get("j1")
        assert job["status"] == JobStatus.QUEUED
        assert job["filename"] == "audio.mp3"
        assert job["created_at"]

    def test_get_unknown_job_raises(self, store):
        with pytest.raises(JobNotFound):
            store.get("nope")

    def test_update_unknown_job_raises(self, store):
        with pytest.raises(JobNotFound):
            store.update("nope", status=JobStatus.FAILED)

    def test_update_bumps_updated_at(self, store):
        store.create("j1", "a.wav")
        store.update("j1", duration=42.5)
        job = store.get("j1")
        assert job["duration"] == "42.5"
        assert job["updated_at"] >= job["created_at"]

    def test_fail_records_status_and_error(self, store):
        store.create("j1", "a.wav")
        store.fail("j1", "boom")
        job = store.get("j1")
        assert job["status"] == JobStatus.FAILED
        assert job["error"] == "boom"

    def test_fail_truncates_huge_error_messages(self, store):
        store.create("j1", "a.wav")
        store.fail("j1", "x" * 5000)
        assert len(store.get("j1")["error"]) == 1000


class TestChunkTracking:
    def test_completion_detected_on_last_chunk(self, store):
        store.create("j1", "a.wav")
        store.init_chunks("j1", 3)
        assert store.mark_chunk_done("j1", 0) is False
        assert store.mark_chunk_done("j1", 1) is False
        assert store.mark_chunk_done("j1", 2) is True

    def test_duplicate_completion_cannot_double_count(self, store):
        store.create("j1", "a.wav")
        store.init_chunks("j1", 2)
        assert store.mark_chunk_done("j1", 0) is False
        # Redelivered task marks the same chunk again: must not finish the job.
        assert store.mark_chunk_done("j1", 0) is False
        assert store.mark_chunk_done("j1", 1) is True

    def test_init_chunks_clears_leftovers_from_retried_preprocess(self, store):
        store.create("j1", "a.wav")
        store.init_chunks("j1", 2)
        store.mark_chunk_done("j1", 0)
        store.init_chunks("j1", 2)  # preprocess retried and re-planned
        assert store.mark_chunk_done("j1", 0) is False

    def test_init_chunks_sets_transcribing_status(self, store):
        store.create("j1", "a.wav")
        store.init_chunks("j1", 5)
        job = store.get("j1")
        assert job["status"] == JobStatus.TRANSCRIBING
        assert job["chunks_total"] == "5"

    def test_single_chunk_job_completes_immediately(self, store):
        store.create("j1", "a.wav")
        store.init_chunks("j1", 1)
        assert store.mark_chunk_done("j1", 0) is True

    def test_chunks_done_counts_progress(self, store):
        store.create("j1", "a.wav")
        store.init_chunks("j1", 3)
        assert store.chunks_done("j1") == 0
        store.mark_chunk_done("j1", 0)
        store.mark_chunk_done("j1", 1)
        assert store.chunks_done("j1") == 2
