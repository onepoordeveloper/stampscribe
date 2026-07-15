"""S3-compatible object storage (MinIO locally, any S3 in production).

Key layout per job:
  jobs/{id}/original{ext}     uploaded file as received
  jobs/{id}/normalized.wav    16 kHz mono PCM
  jobs/{id}/chunks/{i}.wav    chunk audio
  jobs/{id}/results/{i}.json  per-chunk transcription result
  jobs/{id}/transcript.json   final merged transcript
"""

import json
from pathlib import Path
from typing import BinaryIO

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError


def original_key(job_id: str, ext: str) -> str:
    return f"jobs/{job_id}/original{ext}"


def chunk_key(job_id: str, index: int) -> str:
    return f"jobs/{job_id}/chunks/{index}.wav"


def result_key(job_id: str, index: int) -> str:
    return f"jobs/{job_id}/results/{index}.json"


def transcript_key(job_id: str) -> str:
    return f"jobs/{job_id}/transcript.json"


class ObjectStore:
    def __init__(self, endpoint_url: str, access_key: str, secret_key: str, bucket: str) -> None:
        self._bucket = bucket
        self._s3 = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=Config(signature_version="s3v4"),
        )

    def ensure_bucket(self) -> None:
        try:
            self._s3.head_bucket(Bucket=self._bucket)
        except ClientError:
            self._s3.create_bucket(Bucket=self._bucket)

    def upload_fileobj(self, fileobj: BinaryIO, key: str) -> None:
        self._s3.upload_fileobj(fileobj, self._bucket, key)

    def upload_file(self, path: Path, key: str) -> None:
        self._s3.upload_file(str(path), self._bucket, key)

    def download_file(self, key: str, path: Path) -> None:
        self._s3.download_file(self._bucket, key, str(path))

    def put_json(self, key: str, data: dict) -> None:
        self._s3.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=json.dumps(data).encode(),
            ContentType="application/json",
        )

    def get_json(self, key: str) -> dict:
        response = self._s3.get_object(Bucket=self._bucket, Key=key)
        return json.loads(response["Body"].read())

    def exists(self, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=self._bucket, Key=key)
            return True
        except ClientError:
            return False

    def healthy(self) -> bool:
        try:
            self._s3.head_bucket(Bucket=self._bucket)
            return True
        except Exception:
            return False
