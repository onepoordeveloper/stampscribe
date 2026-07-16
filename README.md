# StampScribe

**Self-hosted audio transcription with timestamped segments.** Upload audio in any format, poll a job, get a transcript.

StampScribe is an open-source, self-hosted transcription service. Send it audio in any common format — up to 2 hours per file — and it returns a transcript with per-segment timestamps, in ~100 languages with automatic detection. Long recordings are split at natural pauses and transcribed in parallel across workers, so throughput scales horizontally and a crash never costs more than one chunk.

Built on [faster-whisper](https://github.com/SYSTRAN/faster-whisper), FastAPI, Celery/Redis, and any S3-compatible storage (MinIO out of the box). Full architecture, failure-mode analysis, and trade-offs: [docs/design.md](docs/design.md). Why async jobs on a queue, why Python, why no database, why up-front format normalization: [docs/decisions.md](docs/decisions.md).

## Quick start

```bash
docker compose up --build
```

Transcribe something:

```bash
# Submit a job (mp3, wav, m4a, flac, ogg, opus, webm, mp4, ...)
curl -s -F "file=@meeting.mp3" http://localhost:8000/v1/jobs
# → {"job_id": "3f2a...", "status": "queued"}

# Poll until completed
curl -s http://localhost:8000/v1/jobs/3f2a...
# → {"status": "completed", "language": "en", "duration": 5400.2,
#    "transcript": {"text": "...", "segments": [{"id": 0, "start": 0.0, "end": 4.2, "text": "..."}]}}
```

Interactive API docs at http://localhost:8000/docs. Scale workers with `docker compose up --scale worker=8`.

## API

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/v1/jobs` | Submit an audio file for transcription |
| `GET` | `/v1/jobs/{job_id}` | Job status, progress, and (when done) the transcript |
| `GET` | `/v1/jobs/{job_id}/transcript` | Transcript JSON only |
| `GET` | `/healthz` | Liveness — process is up |
| `GET` | `/readyz` | Readiness — Redis and object storage reachable (503 if not) |

A Postman collection with all endpoints is in [`postman_collection.json`](postman_collection.json); the full OpenAPI spec is served at `/openapi.json`.

### `POST /v1/jobs`

Multipart form upload, field name `file`. Accepted extensions: `mp3, wav, m4a, mp4, flac, ogg, opus, webm, aac, wma, mkv`. Returns `202`:

```json
{"job_id": "3f2a9c...", "status": "queued"}
```

Errors: `415` unsupported file type · `413` file exceeds `MAX_UPLOAD_BYTES` (default 500 MB) · `400` empty file.

### `GET /v1/jobs/{job_id}`

Job lifecycle: `queued → preprocessing → transcribing → completed | failed`. Fields appear as they become known (`duration` after probing, `chunks_done`/`chunks_total` while transcribing, `error` on failure, `transcript` when completed):

```json
{
  "job_id": "3f2a9c...",
  "status": "transcribing",
  "filename": "meeting.mp3",
  "created_at": "2026-07-16T09:12:03+00:00",
  "updated_at": "2026-07-16T09:12:41+00:00",
  "duration": 5400.2,
  "chunks_total": 18,
  "chunks_done": 7
}
```

Returns `404` for unknown job IDs (job records expire after `JOB_TTL_SECONDS`, default 7 days).

### `GET /v1/jobs/{job_id}/transcript`

The transcript document alone — `404` until the job completes:

```json
{
  "language": "en",
  "duration": 5400.2,
  "text": "Full transcript text...",
  "segments": [
    {"id": 0, "start": 0.0, "end": 4.2, "text": "First spoken segment."},
    {"id": 1, "start": 4.2, "end": 9.7, "text": "Second spoken segment."}
  ]
}
```

`start`/`end` are seconds from the beginning of the original file (chunk offsets already merged). `language` is auto-detected.

## How it works

```
upload → API → MinIO (audio) + Redis (job) → preprocess worker (ffmpeg: normalize,
silence-aware chunking) → N transcription workers in parallel (faster-whisper)
→ finalize (merge chunks, offset timestamps) → transcript ready
```

- Files are normalized to 16 kHz mono WAV, then split at silences into ~5-minute chunks that transcribe in parallel — a 2-hour file is ~24 concurrent tasks, and a crash retries one chunk, not the whole file.
- All components are stateless; Celery late-acks + idempotent tasks give at-least-once processing with safe redelivery after worker loss.
- **No database.** Job metadata lives in Redis (with a 7-day TTL) and all artifacts — audio, chunks, transcripts — in S3-compatible object storage. Two dependencies to run, nothing to migrate. If you need queryable job history, the `JobStore` class is the single seam where a relational store would slot in; see the trade-offs in [docs/design.md](docs/design.md).
- First transcription downloads the Whisper model (~500 MB for `small`); the compose setup caches it in a volume. Set `STAMPSCRIBE_WHISPER_MODEL=tiny` for a fast demo.

## Development

```bash
uv sync                     # install (Python ≥3.11, ffmpeg for the audio tests)
uv run pytest --cov         # tests + coverage
uv run pytest tests/unit/test_merge.py -k offsets   # single test
uv run ruff check . && uv run ruff format --check .  # lint
```

Tests run without Redis/MinIO/model — external services are faked, and the full pipeline test drives the real task code with Celery in eager mode.

## Configuration

Every setting is an environment variable prefixed `STAMPSCRIBE_` (defined in `src/stampscribe/config.py`). Set them in `docker-compose.yml`, the K8s ConfigMap (`k8s/config.yaml`), or the shell.

### Transcription

| Variable | Default | Description |
|----------|---------|-------------|
| `STAMPSCRIBE_WHISPER_MODEL` | `small` | Whisper model size — see the table below |
| `STAMPSCRIBE_WHISPER_COMPUTE_TYPE` | `int8` | CTranslate2 quantization: `int8` (fastest on CPU), `int8_float16`, `float16`, `float32` |

Model choice is the main speed/accuracy dial. Rough CPU guidance per worker:

| Model | Download | RAM | Speed (CPU) | Quality |
|-------|----------|-----|-------------|---------|
| `tiny` | ~75 MB | ~1 GB | ~10× realtime | Rough — demos and smoke tests |
| `base` | ~140 MB | ~1 GB | ~7× realtime | Usable for clear audio |
| `small` | ~460 MB | ~2 GB | ~4× realtime | Good default balance |
| `medium` | ~1.5 GB | ~5 GB | ~2× realtime | Noticeably better on accents/noise |
| `large-v3` | ~2.9 GB | ~10 GB | ~1× realtime | Best quality; GPU recommended |

Distilled variants (`distil-small.en`, `distil-large-v3`, …) and any CTranslate2 model from the Hugging Face hub also work — the value is passed straight to faster-whisper. Models download on a worker's first task and are cached in the `whisper-models` volume.

### Chunking

| Variable | Default | Description |
|----------|---------|-------------|
| `STAMPSCRIBE_CHUNK_TARGET_SECONDS` | `300` | Preferred chunk length; cuts happen at the silence nearest this mark |
| `STAMPSCRIBE_CHUNK_MAX_SECONDS` | `600` | Hard cut if speech never pauses; also the single-chunk threshold |
| `STAMPSCRIBE_CHUNK_MIN_SECONDS` | `30` | Never cut earlier than this into a chunk |

Smaller chunks = more parallelism and cheaper retries, but more merge boundaries. Bigger chunks = fewer boundary artifacts, slower turnaround per file.

### Limits & retention

| Variable | Default | Description |
|----------|---------|-------------|
| `STAMPSCRIBE_MAX_UPLOAD_BYTES` | `524288000` (500 MB) | Uploads beyond this are rejected with 413 |
| `STAMPSCRIBE_MAX_DURATION_SECONDS` | `7200` (2 h) | Longer audio fails the job after probing |
| `STAMPSCRIBE_JOB_TTL_SECONDS` | `604800` (7 d) | Job metadata expiry in Redis |

### Reliability

| Variable | Default | Description |
|----------|---------|-------------|
| `STAMPSCRIBE_TASK_MAX_RETRIES` | `3` | Retry attempts per task (exponential backoff with jitter) |
| `STAMPSCRIBE_VISIBILITY_TIMEOUT_SECONDS` | `1800` | How long a task may run before a lost worker's task is redelivered — keep above worst-case chunk time |

### Connections

| Variable | Default | Description |
|----------|---------|-------------|
| `STAMPSCRIBE_REDIS_URL` | `redis://localhost:6379/0` | Queue + job metadata |
| `STAMPSCRIBE_S3_ENDPOINT_URL` | `http://localhost:9000` | Any S3-compatible endpoint (MinIO, AWS S3, R2, …) |
| `STAMPSCRIBE_S3_ACCESS_KEY` / `STAMPSCRIBE_S3_SECRET_KEY` | `minioadmin` | Storage credentials |
| `STAMPSCRIBE_S3_BUCKET` | `stampscribe` | Bucket for audio, chunks, and transcripts |

Example — higher-accuracy setup with tighter uploads:

```bash
STAMPSCRIBE_WHISPER_MODEL=medium \
STAMPSCRIBE_MAX_UPLOAD_BYTES=104857600 \
docker compose up --build --scale worker=4
```

## Kubernetes

```bash
kubectl apply -f k8s/config.yaml -f k8s/redis.yaml -f k8s/minio.yaml \
              -f k8s/api.yaml -f k8s/worker.yaml
```

API autoscales on CPU (HPA); workers autoscale on Redis queue depth (KEDA `ScaledObject`, requires [KEDA](https://keda.sh)).

## License

[MIT](LICENSE)
