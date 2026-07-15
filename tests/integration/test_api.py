import io

import fakeredis
import pytest
from fastapi.testclient import TestClient

from stampscribe.api.main import create_app
from stampscribe.config import Settings
from stampscribe.jobs.models import JobStatus
from stampscribe.jobs.store import JobStore
from stampscribe.storage import object_store as keys
from tests.fakes import InMemoryObjectStore


@pytest.fixture
def env():
    settings = Settings(max_upload_bytes=1024 * 1024)
    store = JobStore(fakeredis.FakeRedis(), ttl_seconds=3600)
    objects = InMemoryObjectStore()
    enqueued: list[tuple[str, str]] = []
    app = create_app(
        settings=settings,
        store=store,
        objects=objects,
        enqueue=lambda job_id, ext: enqueued.append((job_id, ext)),
    )
    return TestClient(app), store, objects, enqueued


def upload(client, filename="meeting.mp3", content=b"fake-audio-bytes"):
    return client.post("/v1/jobs", files={"file": (filename, io.BytesIO(content), "audio/mpeg")})


class TestCreateJob:
    def test_accepts_upload_stores_audio_and_enqueues(self, env):
        client, store, objects, enqueued = env
        response = upload(client)

        assert response.status_code == 202
        body = response.json()
        assert body["status"] == "queued"

        job_id = body["job_id"]
        assert store.get(job_id)["filename"] == "meeting.mp3"
        assert objects.blobs[keys.original_key(job_id, ".mp3")] == b"fake-audio-bytes"
        assert enqueued == [(job_id, ".mp3")]

    def test_rejects_unsupported_extension(self, env):
        client, _, _, enqueued = env
        response = upload(client, filename="report.pdf")
        assert response.status_code == 415
        assert enqueued == []

    def test_rejects_empty_file(self, env):
        client, *_ = env
        assert upload(client, content=b"").status_code == 400

    def test_rejects_oversized_file(self, env):
        client, _, _, enqueued = env
        response = upload(client, content=b"x" * (1024 * 1024 + 1))
        assert response.status_code == 413
        assert enqueued == []

    def test_concurrent_uploads_get_distinct_jobs(self, env):
        client, *_ = env
        ids = {upload(client).json()["job_id"] for _ in range(5)}
        assert len(ids) == 5


class TestGetJob:
    def test_unknown_job_returns_404(self, env):
        client, *_ = env
        assert client.get("/v1/jobs/missing").status_code == 404

    def test_pending_job_has_no_transcript(self, env):
        client, *_ = env
        job_id = upload(client).json()["job_id"]
        body = client.get(f"/v1/jobs/{job_id}").json()
        assert body["status"] == "queued"
        assert "transcript" not in body

    def test_completed_job_includes_transcript(self, env):
        client, store, objects, _ = env
        job_id = upload(client).json()["job_id"]
        transcript = {
            "language": "en",
            "duration": 4.2,
            "text": "hello",
            "segments": [{"id": 0, "start": 0.0, "end": 4.2, "text": "hello"}],
        }
        objects.put_json(keys.transcript_key(job_id), transcript)
        store.update(job_id, status=JobStatus.COMPLETED, language="en", duration=4.2)

        body = client.get(f"/v1/jobs/{job_id}").json()
        assert body["status"] == "completed"
        assert body["transcript"] == transcript

    def test_failed_job_surfaces_error(self, env):
        client, store, _, _ = env
        job_id = upload(client).json()["job_id"]
        store.fail(job_id, "invalid audio: not decodable")
        body = client.get(f"/v1/jobs/{job_id}").json()
        assert body["status"] == "failed"
        assert "invalid audio" in body["error"]


class TestTranscriptEndpoint:
    def test_404_until_completed(self, env):
        client, *_ = env
        job_id = upload(client).json()["job_id"]
        assert client.get(f"/v1/jobs/{job_id}/transcript").status_code == 404

    def test_returns_transcript_when_done(self, env):
        client, store, objects, _ = env
        job_id = upload(client).json()["job_id"]
        objects.put_json(keys.transcript_key(job_id), {"text": "hi", "segments": []})
        store.set_status(job_id, JobStatus.COMPLETED)
        assert client.get(f"/v1/jobs/{job_id}/transcript").json()["text"] == "hi"


class TestHealth:
    def test_healthz(self, env):
        client, *_ = env
        assert client.get("/healthz").json() == {"status": "ok"}

    def test_readyz_with_healthy_dependencies(self, env):
        client, *_ = env
        assert client.get("/readyz").json() == {"status": "ready"}


class TestChunkProgress:
    def test_transcribing_job_reports_progress(self, env):
        client, store, _, _ = env
        job_id = upload(client).json()["job_id"]
        store.init_chunks(job_id, 4)
        store.mark_chunk_done(job_id, 0)

        body = client.get(f"/v1/jobs/{job_id}").json()
        assert body["status"] == "transcribing"
        assert body["chunks_total"] == 4
        assert body["chunks_done"] == 1

    def test_queued_job_has_no_chunk_fields(self, env):
        client, *_ = env
        job_id = upload(client).json()["job_id"]
        body = client.get(f"/v1/jobs/{job_id}").json()
        assert "chunks_total" not in body
