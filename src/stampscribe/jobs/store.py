"""Job metadata store backed by Redis.

Layout per job:
  job:{id}         hash   status, filename, timestamps, duration, language, error, chunks_total
  job:{id}:done    set    indexes of completed chunks (SADD gives idempotent completion tracking)
"""

from datetime import UTC, datetime

import redis

from stampscribe.jobs.models import JobStatus


def _now() -> str:
    return datetime.now(UTC).isoformat()


class JobNotFound(Exception):
    pass


class JobStore:
    def __init__(self, client: redis.Redis, ttl_seconds: int) -> None:
        self._redis = client
        self._ttl = ttl_seconds

    def _key(self, job_id: str) -> str:
        return f"job:{job_id}"

    def _done_key(self, job_id: str) -> str:
        return f"job:{job_id}:done"

    def create(self, job_id: str, filename: str) -> None:
        key = self._key(job_id)
        now = _now()
        self._redis.hset(
            key,
            mapping={
                "job_id": job_id,
                "status": JobStatus.QUEUED,
                "filename": filename,
                "created_at": now,
                "updated_at": now,
            },
        )
        self._redis.expire(key, self._ttl)

    def get(self, job_id: str) -> dict[str, str]:
        data = self._redis.hgetall(self._key(job_id))
        if not data:
            raise JobNotFound(job_id)
        return {
            k.decode() if isinstance(k, bytes) else k: v.decode() if isinstance(v, bytes) else v
            for k, v in data.items()
        }

    def update(self, job_id: str, **fields: str | int | float) -> None:
        if not self._redis.exists(self._key(job_id)):
            raise JobNotFound(job_id)
        self._redis.hset(self._key(job_id), mapping={**fields, "updated_at": _now()})

    def set_status(self, job_id: str, status: JobStatus) -> None:
        self.update(job_id, status=status)

    def fail(self, job_id: str, error: str) -> None:
        self.update(job_id, status=JobStatus.FAILED, error=error[:1000])

    def init_chunks(self, job_id: str, total: int) -> None:
        self.update(job_id, chunks_total=total, status=JobStatus.TRANSCRIBING)
        # Clear any leftovers from a retried preprocess run.
        self._redis.delete(self._done_key(job_id))

    def chunks_done(self, job_id: str) -> int:
        return int(self._redis.scard(self._done_key(job_id)))

    def mark_chunk_done(self, job_id: str, index: int) -> bool:
        """Record chunk completion. Returns True iff this completion finished the job.

        SADD is idempotent, so a redelivered task can't double-count, and only the
        call that adds the final missing index observes the complete set — that
        caller (and no other) must enqueue finalization.
        """
        done_key = self._done_key(job_id)
        added = self._redis.sadd(done_key, index)
        self._redis.expire(done_key, self._ttl)
        if not added:
            return False
        total = int(self.get(job_id).get("chunks_total", 0))
        return total > 0 and self._redis.scard(done_key) >= total
