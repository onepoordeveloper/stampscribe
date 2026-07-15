# StampScribe — Design

## Problem

Accept an audio file (any common format, up to 2 hours), return a transcript with timestamps. The service must be open source end-to-end, horizontally scalable, reliable, and fault tolerant. Concurrent uploads and retry/recovery are explicit requirements.

## API contract

Async job model — transcription is minutes of compute, far too slow for a synchronous response.

| Endpoint | Purpose |
|----------|---------|
| `POST /v1/jobs` (multipart upload) | Accept audio, return `202` with a job ID |
| `GET /v1/jobs/{id}` | Job status; includes the transcript when completed |
| `GET /v1/jobs/{id}/transcript` | Transcript JSON only (404 until completed) |
| `GET /healthz` / `GET /readyz` | Liveness / readiness (Redis + object store checks) |

Transcript output: full text plus segment-level timestamps —
`{"language": "en", "duration": 5400.2, "text": "...", "segments": [{"id": 0, "start": 0.0, "end": 4.2, "text": "..."}]}`.

## Architecture

```
client ──▶ API (FastAPI, stateless, N replicas)
              │  store original audio ──▶ MinIO (S3)
              │  create job metadata ──▶ Redis
              └─ enqueue preprocess ──▶ Redis (Celery queue)
                                          │
                          preprocess worker (ffmpeg)
                            normalize → probe → silence-aware chunking
                            upload chunks → fan out N transcribe tasks
                                          │
                     transcription workers (faster-whisper, M replicas)
                            chunk → segments JSON → MinIO
                            last finished chunk triggers finalize
                                          │
                                   finalize task
                            merge chunk results (offset timestamps)
                            → transcript.json in MinIO, job COMPLETED
```

Every component is stateless; all state lives in Redis (job metadata, queue) and MinIO (audio, chunks, results). Scaling any tier means adding replicas.

### Component choices

| Component | Choice | Why |
|-----------|--------|-----|
| STT engine | faster-whisper (CTranslate2) | Best open-source accuracy/speed trade-off on CPU, native segment timestamps, ~100 languages with auto-detect, MIT license |
| API | FastAPI | Async I/O for concurrent uploads, Pydantic validation, OpenAPI for free |
| Queue | Celery on Redis | Battle-tested delivery semantics: late acks, redelivery on worker loss, per-task retries with backoff |
| Job metadata | Redis hashes | Already deployed for the queue; atomic chunk-completion tracking |
| Object storage | MinIO | S3-compatible, open source; swaps for real S3/GCS in production without code changes |
| Media handling | ffmpeg | Decodes effectively every audio format; silence detection for chunk boundaries |

### Job lifecycle

`queued → preprocessing → transcribing → completed | failed`

1. **Upload** — API streams the file to a temp location enforcing the size cap, validates the extension, uploads the original to MinIO, writes job metadata to Redis, enqueues `preprocess`.
2. **Preprocess** — ffmpeg normalizes to 16 kHz mono WAV (this is where "multiple audio formats" is solved: everything downstream sees one format). ffprobe validates duration ≤ 2 h. Silence detection finds natural pause points; the chunk planner cuts the file at pauses closest to the 5-minute target (hard cut at 10 min if speech never pauses). Chunks upload to MinIO; one `transcribe_chunk` task per chunk fans out.
3. **Transcribe** — each worker pulls a chunk, runs faster-whisper (language auto-detected per chunk), writes `results/{index}.json` to MinIO, and marks the chunk done in Redis. The worker that completes the last chunk enqueues `finalize`.
4. **Finalize** — reads all chunk results, shifts each segment by its chunk offset, merges into one transcript (language = duration-weighted majority across chunks), writes `transcript.json`, marks the job completed.

### Why chunking

A 2-hour file on a CPU worker with the `small` model takes roughly 1–2 hours as a single task. Chunking to ~5-minute pieces:

- **Latency** — a 2 h file becomes ~24 parallel tasks; wall-clock time approaches the duration of one chunk (given enough workers).
- **Fault tolerance** — a crash retries one 5-minute chunk, not 2 hours of work.
- **Utilization** — small tasks pack evenly onto workers; one giant file can't head-of-line-block a queue of short files.

Cost: merge complexity and a risk of splitting mid-word. Cutting at detected silences (not fixed intervals) removes most of that risk; a hard cut only happens after 10 minutes of pause-free speech.

## Fault tolerance & recovery

| Failure | Handling |
|---------|----------|
| Worker crash / OOM mid-task | `acks_late` + `reject_on_worker_lost`: the task is redelivered after the visibility timeout and another worker picks it up |
| Transient task error (network, storage) | Celery autoretry with exponential backoff + jitter, max 3 attempts |
| Retries exhausted | Job marked `failed` with the error message; original audio kept in MinIO for manual replay |
| Duplicate execution (redelivery races) | Tasks are idempotent: chunk results are written to deterministic keys and skipped if already present; chunk-done tracking uses a Redis set (`SADD`), so double completion can't double-count |
| Finalize trigger exactly-once | `SADD` returns whether the member was new; only the writer that transitions the set to complete enqueues finalize. Finalize itself is idempotent (safe to re-run) |
| API instance dies mid-upload | Client gets a connection error and re-uploads — no partial job is created (job metadata is written only after the original is safely in MinIO) |
| Redis restart | Persistence (AOF) retains job metadata and queued tasks; in-flight tasks are redelivered |
| Poison messages (input that always crashes) | Retry cap prevents infinite loops; the job fails cleanly instead of clogging the queue |

Visibility timeout is set above the worst-case chunk processing time (30 min for a 10-min max chunk on CPU) so slow tasks aren't falsely redelivered while genuinely lost tasks are recovered.

## Scalability

- **API tier**: stateless; scale on CPU/RPS behind a load balancer. Upload throughput is I/O-bound and never the bottleneck.
- **Worker tier**: stateless; throughput scales linearly with replica count. Scale on queue depth — the K8s setup includes a KEDA `ScaledObject` autoscaling workers on Redis queue length (HPA on CPU as the fallback).
- **Redis**: single instance handles far more job-metadata traffic than transcription compute can generate. Growth path: managed Redis / Sentinel for HA.
- **MinIO**: distributed mode or a managed S3 for production.
- **Backpressure**: the queue absorbs bursts of concurrent uploads; workers drain at their own pace. The size cap and duration cap bound per-job resource usage.

## Trade-offs & assumptions

- **CPU-only inference** — cheap, runs anywhere, horizontally scalable. GPUs would be ~10× faster per file; the design doesn't change (workers are the only tier that would use them). Acceptable default for self-hosting; set device/compute type for GPU nodes.
- **Whisper `small` model by default** — balance of speed and accuracy on CPU; configurable via `WHISPER_MODEL` (e.g. `medium` for accuracy, `tiny` for speed).
- **Per-chunk language detection with majority vote** — a single detection pass in preprocess would be more consistent for mixed-language edge cases but would require loading the model in the preprocessing worker. Accepted inconsistency risk is low.
- **Segment merge at chunk boundaries** — a sentence spanning a silence-cut boundary appears as two segments. Acceptable for segment-level output; word-level timestamps + overlap-merge would fix it if ever needed.
- **Polling, no webhooks** — simplest reliable contract. Webhooks (with delivery retries) are an additive feature.
- **No auth** — production would front this with API keys/OAuth at a gateway plus per-client rate limits. Out of scope by agreement.
- **Retention** — job metadata expires from Redis after 7 days (TTL); object storage cleanup would be a lifecycle rule in production. Max upload 500 MB, max duration 2 h.
- **At-least-once, not exactly-once** — Celery on Redis gives at-least-once delivery; idempotent tasks make duplicates harmless. True exactly-once isn't achievable and isn't needed.
- **Postgres-free** — Redis holds job metadata to keep the moving parts minimal. At real production scale a relational store for job history/querying would be added; the `JobStore` interface isolates that change.

## Production hardening (documented, not implemented)

Auth + rate limiting at a gateway, webhook callbacks, Prometheus metrics + Grafana dashboards (queue depth, job latency, failure rate), tracing, Redis Sentinel, MinIO distributed mode, malware scanning of uploads, per-tenant quotas, S3 lifecycle policies, dead-letter queue consumer with alerting.
