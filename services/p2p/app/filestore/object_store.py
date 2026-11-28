"""File storage behind one interface: a local folder (default) or S3-compatible storage (MinIO).
P2.2 (owner decision B2, 27 Nov): vendor quote PDFs, stored with their sha256. Nothing is erased (financial records;
the number of years is open in docs/P2P_DESIGN.md section 14).

Which one is used is chosen in app/core/wiring.py from STORAGE_BACKEND. Same code as services/knowledge
(app/storage/object_store.py), without delete: P2P never removes a stored file. The folder is called "filestore"
because the root .gitignore ignores every folder named storage/ (data folders).
"""
import asyncio
from pathlib import Path
from typing import Any, Protocol


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...
    async def get(self, key: str) -> bytes: ...


class LocalFolderStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if self.root not in path.parents:  # '..' se folder ke bahar jaane ki koshish
            raise ValueError("storage key leaves the storage folder")
        return path

    async def put(self, key: str, data: bytes) -> None:
        path = self._path(key)

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)  # poori file likhne ke baad hi asli naam

        await asyncio.to_thread(write)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._path(key).read_bytes)


class S3ObjectStore:
    """Files in one bucket of an S3-compatible store (MinIO in Docker, bucket made by minio-init)."""

    def __init__(self, client: Any, bucket: str) -> None:
        self.client = client
        self.bucket = bucket

    @classmethod
    def from_settings(cls, settings: Any) -> "S3ObjectStore":
        import boto3  # only needed in S3 mode

        client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key.get_secret_value(),
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
            region_name=settings.s3_region,
        )
        return cls(client, settings.s3_bucket)

    @staticmethod
    def _key(key: str) -> str:
        parts = key.split("/")
        if "\\" in key or any(p in ("", ".", "..") for p in parts):
            raise ValueError("storage key must be a plain relative path")
        return key

    async def put(self, key: str, data: bytes) -> None:
        await asyncio.to_thread(self.client.put_object, Bucket=self.bucket, Key=self._key(key), Body=data)

    async def get(self, key: str) -> bytes:
        def read() -> bytes:
            return self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read()

        return await asyncio.to_thread(read)
