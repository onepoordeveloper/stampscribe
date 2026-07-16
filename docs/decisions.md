# Architecture Decision Records

Rationale for the decisions that shaped StampScribe, including the options that lost. The system-level view lives in [design.md](design.md); this document explains *why* at the decision level.

---

## ADR-1: Async jobs on a queue (not synchronous request/response)

**Context.** Transcription is minutes of compute — a 2-hour file on CPU takes on the order of its own duration to process. Uploads arrive concurrently and in bursts. Something must reconcile a fast ingest tier with slow, expensive processing.

**Options.**

1. **Synchronous API** — client uploads and holds the connection until the transcript returns.
2. **In-process background work** — accept the upload, process it on a thread/background task inside the API service, client polls.
3. **Async jobs on an external queue** — API enqueues to Redis, separate worker processes consume; client polls a job ID.

**Decision: async jobs on an external queue (Celery on Redis).**

- **Synchronous dies on arithmetic alone.** Holding an HTTP connection for minutes to hours exceeds every sensible client, proxy, and load-balancer timeout; one slow file would pin a connection and its resources for its entire duration. It also couples ingest capacity to processing capacity — exactly the two things that must scale independently.
- **In-process background work fails the reliability requirements.** Work living inside the API process dies with the process — a crash or a deploy loses every in-flight job silently. There's no admission control either: a burst of uploads becomes a burst of concurrent inference on the API host until it falls over.
- **The external queue is what makes the reliability and scaling stories real, not aspirational:**
  - *Backpressure* — bursts of concurrent uploads land in Redis and wait; workers drain at their own pace. Ingest rate and processing rate are fully decoupled.
  - *Crash recovery* — late acks mean a task is only acknowledged after completion; a dead worker's task is redelivered to a live one. Queued work survives restarts (Redis AOF).
  - *Independent scaling* — the worker tier scales on queue depth (KEDA) without touching the API; the API scales on request load without touching workers.
  - *Retry semantics for free* — per-task backoff, retry caps, and failure isolation are queue-library primitives rather than hand-rolled code.
- **Job ID + polling is the simplest contract that survives all of the above.** The client's view — `202` now, ask again later — stays identical whether the job takes ten seconds or an hour, whether it retried twice, or whether a worker died mid-way through.

Celery-on-Redis over RabbitMQ/Kafka: Redis was needed anyway for job metadata, Celery provides the delivery semantics required (late acks, redelivery, backoff), and a second broker technology adds operational weight without adding a capability this system uses. Kafka's replay/streaming strengths solve problems this workload doesn't have.

**Consequences.** Clients must poll (webhooks are an additive feature later, with delivery retries). Results are eventually consistent — status is a snapshot, not a live stream. A job store becomes necessary (see ADR-3). All accepted: the polling contract is conventional for transcription APIs (this mirrors how commercial STT APIs work), and the alternative architectures fail the stated requirements outright rather than trading against them.

---

## ADR-2: Python end-to-end (not Node.js)

**Context.** The service has two tiers with different profiles: an I/O-bound API (accept uploads, enqueue, serve status) and CPU-bound workers (speech-to-text inference). Node.js excels at the first; the inference ecosystem lives in Python.

**Options.**

1. **Python everywhere** — FastAPI for the API, Python workers calling faster-whisper in-process.
2. **Node API + Python workers** — polyglot split along the tier boundary.
3. **Node everywhere** — requires whisper.cpp bindings or an ONNX port for inference.

**Decision: Python everywhere.**

- faster-whisper is a Python library. Workers call it in-process — no subprocess bridge, no serialization boundary, no second runtime to manage. Node has no native equivalent; option 3 means less-maintained bindings with fewer features, and option 2 means two Dockerfiles, two dependency trees, two test setups for a service where one tier does trivial work.
- Node's headline advantage — high-concurrency I/O — buys nothing here. The API only streams uploads to object storage and enqueues; the bottleneck is transcription compute, always. FastAPI's async I/O handles concurrent uploads fine, and the API tier scales horizontally regardless of language.
- Python's classic weakness, the GIL, is also irrelevant: parallelism comes from multiple worker *processes/containers*, and faster-whisper's heavy lifting happens in native CTranslate2 code that releases the GIL anyway.
- One language means the queue library (Celery), the ML library, and the API share models, config, and tests. The mature Python task-queue ecosystem (late acks, backoff, redelivery) maps directly onto the reliability requirements.

**Consequences.** Single runtime, single test suite, simplest possible codebase for the given requirements. If the API tier ever needed extreme raw HTTP throughput (it won't — see above), it could be swapped independently since the tiers only communicate through Redis and object storage.

---

## ADR-3: No database

**Context.** Jobs need persistent state: status, filename, duration, chunk progress, errors. The reflexive choice is Postgres.

**Options.**

1. **PostgreSQL** for job metadata (+ Redis for the queue, MinIO for blobs) — three stateful services.
2. **Redis for metadata and queue**, MinIO for blobs — two stateful services.

**Decision: no database — Redis hashes for metadata, object storage for artifacts.**

- The access pattern decides it: job metadata is only ever read and written **by job ID**. No joins, no cross-job queries, no multi-entity transactions exist anywhere in the API surface. Key-value access is exactly what Redis hashes are.
- Redis was already in the stack as the Celery broker, so metadata storage added zero new infrastructure. A database would add a third stateful component — schema migrations, connection pooling, another failure mode, another thing to run in every dev environment — purchasing capabilities nothing currently uses.
- The one non-trivial coordination problem — atomically detecting "the last chunk just finished, exactly one worker must trigger the merge" — is *easier* in Redis (`SADD` is atomic and reports newness) than in SQL, where the same guarantee needs `SELECT ... FOR UPDATE` or careful upsert logic.
- Large artifacts (audio, chunks, transcripts) were never a database question; object storage is the right tool for blobs regardless.

**What this costs, knowingly.** No queryable history ("all failed jobs this week", per-user listings), no relational integrity, and Redis AOF durability rather than a WAL — mitigated by job records being reconstructible (original audio survives in MinIO, so any job is replayable) and by the 7-day TTL matching the metadata's actual lifespan.

**Reversal plan.** All persistence goes through the `JobStore` class; nothing else in the codebase knows Redis exists. The trigger for adding Postgres is a real requirement for queries beyond get-by-ID — realistically arriving bundled with auth/multi-tenancy (users, quotas, listings). At that point a Postgres-backed `JobStore` is a one-file swap, and Redis stays on as the queue broker.

---

## ADR-4: Normalize every input to 16 kHz mono WAV (despite the added step)

**Context.** Inputs arrive as mp3, m4a, ogg, opus, webm, flac, aac, even audio tracks inside video containers. Something must reconcile that variety with the pipeline. An extra ffmpeg decode pass looks like added latency — why pay it?

**Options.**

1. **Feed original files straight to Whisper** — faster-whisper can decode most formats itself.
2. **Normalize once at ingest** to 16 kHz mono PCM WAV, then chunk and transcribe only WAV.

**Decision: normalize once, up front.**

- **The lag is negligible in context.** ffmpeg decodes audio at hundreds of times real-time; a full 2-hour file normalizes in roughly 10–20 seconds, against 30–120+ minutes of transcription compute. The step costs ~1% of pipeline time — and it's paid **once per file**, in the preprocessing worker, off the request path (the client already has its job ID).
- **It isn't even extra work.** Whisper models consume 16 kHz mono internally — feeding a 44.1 kHz stereo mp3 to faster-whisper makes *it* resample and downmix, per chunk. Normalizing up front moves a cost that would be paid N times (once per chunk) to once per file.
- **Chunking needs the decode anyway.** Silence detection must examine the actual signal, and cutting compressed formats at arbitrary points is unreliable (inter-frame dependencies, container quirks). PCM WAV cuts cleanly on sample boundaries with stream-copy — chunk extraction becomes trivial and exact, which protects the one thing this product must get right: timestamp accuracy.
- **Every downstream stage sees exactly one format.** Transcription workers, retry paths, and tests never branch on codec. Format weirdness is caught at a single choke point and fails the job immediately with a clear "invalid audio" error, instead of surfacing as a cryptic inference failure three stages later.
- Validation comes free: the same pass probes duration (enforcing the 2-hour cap) and rejects undecodable input before any expensive work runs.

**Consequences.** One extra ~1%-of-runtime step and temporarily double storage per file (original + normalized WAV; the WAV is discarded with the temp directory, chunks live in object storage). In exchange: single-format simplicity everywhere downstream, exact chunk cuts, cheaper per-chunk inference, and early, clean failure for bad input.

---

## Related decisions

Documented in [design.md](design.md): async jobs over synchronous API, silence-aware chunking over single-pass processing (§ Why chunking), Celery/Redis over RabbitMQ/Kafka, at-least-once delivery with idempotent tasks over exactly-once claims, CPU-only inference, polling over webhooks, and no auth in scope.
