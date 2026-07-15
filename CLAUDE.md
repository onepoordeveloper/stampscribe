# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

**StampScribe** — an open-source, horizontally scalable, fault-tolerant audio transcription service (Python package `stampscribe`, env prefix `STAMPSCRIBE_`). Client uploads an audio file, gets a job ID, polls for a transcript with segment-level timestamps.

Components: architecture/design doc, service code, deployment setup (Docker Compose, K8s manifests), tests + CI, and documented trade-offs/assumptions.

## Locked scope decisions

- **Stack**: Python end-to-end — FastAPI for the API, Python workers calling faster-whisper (CTranslate2) directly.
- **Processing model**: async jobs. `POST /jobs` with audio file → job ID → `GET /jobs/{id}` polling. No webhooks in MVP.
- **STT engine**: faster-whisper, multilingual with language auto-detect, CPU-only inference, containerized.
- **Output**: JSON with segment-level timestamps (start/end per segment).
- **Long files**: max 2 hours. Files are split on silence boundaries into ~5–10 min chunks, fanned out to workers in parallel, and merged with offset-adjusted timestamps. Retry happens per chunk, not per file.
- **Input formats**: multiple audio formats accepted; ffmpeg normalizes everything to 16 kHz mono WAV/PCM before chunking.
- **Queue + storage**: Redis-backed task queue (with acks, retries, dead-lettering) + MinIO (S3-compatible) for audio files, chunks, and results.
- **Reliability requirements**: concurrent uploads, per-chunk retry with backoff, recovery from worker crashes (unacked tasks get redelivered), idempotent chunk processing.
- **Auth**: none in the MVP — documented as a production concern in the design doc.

## Architecture

Three runtime components, all stateless (state lives in Redis + MinIO):

1. **API service** (FastAPI): accepts uploads, validates input, stores audio in MinIO, creates job metadata, enqueues a preprocessing task, serves job status/results.
2. **Preprocessing worker**: ffmpeg format normalization, silence-aware chunking, fan-out of per-chunk transcription tasks.
3. **Transcription workers**: pull chunk tasks from Redis, run faster-whisper, write per-chunk results to MinIO. A finalizer step merges chunks (timestamp offsets) into the final transcript when all chunks complete.

Scaling = add more worker containers. Fault tolerance = queue acks + redelivery + per-chunk idempotent retries.

## Commands

Standard entry points (keep these working as the project evolves):

```bash
docker compose up --build        # full stack: api, workers, redis, minio
uv sync                          # install deps (uv-managed project)
uv run pytest                    # run tests
uv run pytest tests/unit/test_merge.py::test_name   # single test
uv run ruff check . && uv run ruff format --check . # lint/format
```

## Conventions

- Documents live in `docs/` (design doc, trade-offs, assumptions, open questions).
- Timestamp merge logic (chunk offset math) is the highest-risk correctness area — keep it pure, isolated, and heavily unit-tested.
- Transcription is the bottleneck, never the API tier; don't optimize HTTP handling at the cost of clarity.
