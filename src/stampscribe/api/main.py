"""FastAPI app factory.

Dependencies (job store, object store, task enqueuer) hang off app.state so tests
can construct the app with fakes and no running Redis/MinIO/Celery.
"""

import logging
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from stampscribe.api.schemas import JobCreated, JobDetail, Transcript
from stampscribe.config import Settings, get_settings
from stampscribe.jobs.models import ALLOWED_EXTENSIONS, JobStatus
from stampscribe.jobs.store import JobNotFound, JobStore
from stampscribe.storage import object_store as keys
from stampscribe.storage.object_store import ObjectStore

logger = logging.getLogger(__name__)

COPY_CHUNK_BYTES = 1024 * 1024


def _default_enqueue(job_id: str, ext: str) -> None:
    from stampscribe.worker.tasks import preprocess

    preprocess.delay(job_id, ext)


def create_app(
    settings: Settings | None = None,
    store: JobStore | None = None,
    objects: ObjectStore | None = None,
    enqueue: Callable[[str, str], None] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="StampScribe", version="0.1.0")

    if store is None:
        import redis

        store = JobStore(redis.Redis.from_url(settings.redis_url), settings.job_ttl_seconds)
    if objects is None:
        objects = ObjectStore(
            settings.s3_endpoint_url,
            settings.s3_access_key,
            settings.s3_secret_key,
            settings.s3_bucket,
        )
    app.state.store = store
    app.state.objects = objects
    app.state.enqueue = enqueue or _default_enqueue
    app.state.settings = settings

    @app.exception_handler(JobNotFound)
    async def job_not_found(_request: Request, exc: JobNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"error": f"job not found: {exc}"})

    @app.post("/v1/jobs", response_model=JobCreated, status_code=202)
    async def create_job(request: Request, file: UploadFile) -> JobCreated:
        ext = Path(file.filename or "").suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=415,
                detail=f"unsupported file type {ext or '(none)'}; "
                f"allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
            )

        job_id = uuid.uuid4().hex
        state = request.app.state

        # Spool to disk with a hard size cap so one oversized upload can't hurt the API.
        with tempfile.NamedTemporaryFile() as spool:
            copied = 0
            while chunk := await file.read(COPY_CHUNK_BYTES):
                copied += len(chunk)
                if copied > state.settings.max_upload_bytes:
                    raise HTTPException(status_code=413, detail="file exceeds size limit")
                spool.write(chunk)
            if copied == 0:
                raise HTTPException(status_code=400, detail="empty file")
            spool.seek(0)
            state.objects.upload_fileobj(spool, keys.original_key(job_id, ext))

        # Metadata is written only after the audio is durably stored — a crash
        # before this point leaves no half-created job.
        state.store.create(job_id, file.filename or f"upload{ext}")
        state.enqueue(job_id, ext)
        logger.info("job %s: accepted %s (%d bytes)", job_id, file.filename, copied)
        return JobCreated(job_id=job_id, status=JobStatus.QUEUED)

    @app.get("/v1/jobs/{job_id}", response_model=JobDetail, response_model_exclude_none=True)
    async def get_job(request: Request, job_id: str) -> JobDetail:
        state = request.app.state
        job = state.store.get(job_id)
        detail = JobDetail(
            job_id=job["job_id"],
            status=JobStatus(job["status"]),
            filename=job["filename"],
            created_at=job["created_at"],
            updated_at=job["updated_at"],
            duration=float(job["duration"]) if job.get("duration") else None,
            language=job.get("language") or None,
            error=job.get("error"),
        )
        if job.get("chunks_total"):
            detail.chunks_total = int(job["chunks_total"])
            detail.chunks_done = state.store.chunks_done(job_id)
        if detail.status == JobStatus.COMPLETED:
            detail.transcript = Transcript.model_validate(
                state.objects.get_json(keys.transcript_key(job_id))
            )
        return detail

    @app.get("/v1/jobs/{job_id}/transcript")
    async def get_transcript(request: Request, job_id: str) -> dict:
        state = request.app.state
        job = state.store.get(job_id)
        if job["status"] != JobStatus.COMPLETED:
            raise HTTPException(
                status_code=404, detail=f"transcript not ready (status: {job['status']})"
            )
        return state.objects.get_json(keys.transcript_key(job_id))

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(request: Request) -> dict:
        state = request.app.state
        try:
            state.store._redis.ping()
        except Exception as exc:
            raise HTTPException(status_code=503, detail="redis unavailable") from exc
        if not state.objects.healthy():
            raise HTTPException(status_code=503, detail="object store unavailable")
        return {"status": "ready"}

    return app


def app() -> FastAPI:  # uvicorn entrypoint (factory)
    application = create_app()
    application.state.objects.ensure_bucket()
    return application
