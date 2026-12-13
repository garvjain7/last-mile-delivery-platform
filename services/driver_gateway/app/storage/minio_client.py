"""Synchronous MinIO client; callers run uploads in a worker thread."""

from io import BytesIO

from minio import Minio
from minio.error import S3Error
from urllib3 import PoolManager
from urllib3.util import Retry, Timeout
from services.driver_gateway.app.config import config

class MinIOStorageClient:
    """Storage client managing multi-part POD photo uploads to MinIO bucket."""

    def __init__(self):
        self.http_client = PoolManager(
            timeout=Timeout(connect=3.0, read=15.0),
            retries=Retry(total=0),
            maxsize=10,
        )
        self.client = Minio(
            config.minio_endpoint,
            access_key=config.minio_access_key,
            secret_key=config.minio_secret_key,
            secure=config.minio_secure,
            http_client=self.http_client,
        )
        self.bucket_name = config.minio_bucket

    def close(self) -> None:
        """Close idle HTTP connections when Driver Gateway shuts down."""
        self.http_client.clear()

    def upload_evidence(self, object_key: str, file_data: bytes, content_type: str) -> str:
        """Store a private object and return its stable bucket key."""
        if not self.client.bucket_exists(self.bucket_name):
            try:
                self.client.make_bucket(self.bucket_name)
            except S3Error as exc:
                if exc.code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                    raise
        self.client.put_object(
            self.bucket_name,
            object_key,
            BytesIO(file_data),
            length=len(file_data),
            content_type=content_type,
        )
        return object_key


storage = MinIOStorageClient()
