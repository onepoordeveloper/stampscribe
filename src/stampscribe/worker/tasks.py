"""Celery tasks: preprocess → fan-out transcribe_chunk → finalize.

Reliability model:
- acks_late + reject_on_worker_lost: a crashed worker's task is redelivered.
- autoretry with exponential backoff for transient failures, capped attempts.
- Idempotent tasks: results land at deterministic object keys and are skipped if
  present; chunk completion uses SADD so duplicates can't double-count.
- Retries exhausted → the job is marked failed instead of poisoning the queue.
"""

import logging
import tempfile
from functools import lru_cache
from pathlib import Path

from celery import Celery

from stampscribe.audio import chunking, normalize
from stampscribe.config import get_settings
from stampscribe.jobs.models import JobStatus
from stampscribe.jobs.store import JobStore
from stampscribe.storage import object_store as keys
from stampscribe.storage.object_store import ObjectStore

logger = logging.getLogger(__name__)
settings = get_settings()

celery_app = Celery("stampscribe", broker=settings.redis_url, backend=None)
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # long tasks: don't hoard work a free worker could take
    broker_transport_options={"visibility_timeout": settings.visibility_timeout_seconds},
    task_default_queue="stampscribe",
)

_RETRY_POLICY = {
    "autoretry_for": (Exception,),
    "retry_backoff": True,
    "retry_backoff_max": 300,
    "retry_jitter": True,
    "max_retries": settings.task_max_retries,
}


@lru_cache
def get_store() -> JobStore:
    import redis

    return JobStore(redis.Redis.from_url(settings.redis_url), settings.job_ttl_seconds)


@lru_cache
def get_objects() -> ObjectStore:
    return ObjectStore(
        settings.s3_endpoint_url,
        settings.s3_access_key,
        settings.s3_secret_key,
        settings.s3_bucket,
    )


def _fail_if_final(task, job_id: str, exc: Exception) -> None:
    """On the last allowed attempt, mark the job failed so it terminates cleanly."""
    if task.request.retries >= settings.task_max_retries:
        logger.error("job %s: retries exhausted: %s", job_id, exc)
        get_store().fail(job_id, str(exc))


@celery_app.task(bind=True, **_RETRY_POLICY)
def preprocess(self, job_id: str, ext: str) -> None:
    store, objects = get_store(), get_objects()
    try:
        store.set_status(job_id, JobStatus.PREPROCESSING)
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            original = tmpdir / f"original{ext}"
            wav = tmpdir / "normalized.wav"

            objects.download_file(keys.original_key(job_id, ext), original)
            normalize.normalize(original, wav)

            duration = normalize.probe_duration(wav)
            if duration > settings.max_duration_seconds:
                store.fail(
                    job_id,
                    f"audio is {duration:.0f}s, exceeds max {settings.max_duration_seconds:.0f}s",
                )
                return
            store.update(job_id, duration=round(duration, 3))

            silences = chunking.parse_silences(normalize.detect_silences(wav))
            chunks = chunking.plan_chunks(
                duration,
                silences,
                target=settings.chunk_target_seconds,
                max_len=settings.chunk_max_seconds,
                min_len=settings.chunk_min_seconds,
            )

            for chunk in chunks:
                piece = tmpdir / f"chunk_{chunk.index}.wav"
                normalize.cut(wav, piece, chunk.start, chunk.end)
                objects.upload_file(piece, keys.chunk_key(job_id, chunk.index))

        store.init_chunks(job_id, len(chunks))
        for chunk in chunks:
            transcribe_chunk.delay(job_id, chunk.index, chunk.start)
        logger.info("job %s: %d chunks queued (%.0fs audio)", job_id, len(chunks), duration)
    except normalize.AudioError as exc:
        store.fail(job_id, f"invalid audio: {exc}")  # not retryable — input won't improve
    except Exception as exc:
        _fail_if_final(self, job_id, exc)
        raise


@celery_app.task(bind=True, **_RETRY_POLICY)
def transcribe_chunk(self, job_id: str, index: int, offset: float) -> None:
    store, objects = get_store(), get_objects()
    try:
        rkey = keys.result_key(job_id, index)
        if objects.exists(rkey):  # redelivered after a crash mid-completion: work is done
            logger.info("job %s chunk %d: result exists, skipping", job_id, index)
        else:
            from stampscribe.worker.engine import transcribe_file

            with tempfile.TemporaryDirectory() as tmp:
                chunk_path = Path(tmp) / "chunk.wav"
                objects.download_file(keys.chunk_key(job_id, index), chunk_path)
                result = transcribe_file(chunk_path)

            result.update(index=index, offset=offset)
            objects.put_json(rkey, result)

        if store.mark_chunk_done(job_id, index):
            finalize.delay(job_id)
    except Exception as exc:
        _fail_if_final(self, job_id, exc)
        raise


@celery_app.task(bind=True, **_RETRY_POLICY)
def finalize(self, job_id: str) -> None:
    from stampscribe.merge import merge_chunk_results

    store, objects = get_store(), get_objects()
    try:
        total = int(store.get(job_id)["chunks_total"])
        results = [objects.get_json(keys.result_key(job_id, i)) for i in range(total)]
        transcript = merge_chunk_results(results)
        objects.put_json(keys.transcript_key(job_id), transcript)
        store.update(
            job_id,
            status=JobStatus.COMPLETED,
            language=transcript["language"] or "",
            duration=transcript["duration"],
        )
        logger.info("job %s: completed (%d segments)", job_id, len(transcript["segments"]))
    except Exception as exc:
        _fail_if_final(self, job_id, exc)
        raise
