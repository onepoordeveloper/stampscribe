from pydantic import BaseModel

from stampscribe.jobs.models import JobStatus


class Segment(BaseModel):
    id: int
    start: float
    end: float
    text: str


class Transcript(BaseModel):
    language: str | None
    duration: float
    text: str
    segments: list[Segment]


class JobCreated(BaseModel):
    job_id: str
    status: JobStatus


class JobDetail(BaseModel):
    job_id: str
    status: JobStatus
    filename: str
    created_at: str
    updated_at: str
    duration: float | None = None
    language: str | None = None
    chunks_total: int | None = None
    chunks_done: int | None = None
    error: str | None = None
    transcript: Transcript | None = None
