"""File storage behind one interface: a local folder (default) or S3-compatible storage (MinIO).

Which one is used is chosen in app/core/wiring.py from the STORAGE_BACKEND setting.
"""
import asyncio
from pathlib import Path
from typing import Any, Protocol


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...
    async def get(self, key: str) -> bytes: ...
    async def ping(self) -> None: ...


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

    async def ping(self) -> None:
        def check() -> None:
            self.root.mkdir(parents=True, exist_ok=True)
            probe = self.root / ".health"
            probe.write_bytes(b"ok")
            probe.unlink()

        await asyncio.to_thread(check)


class S3ObjectStore:
    """Files in one bucket of an S3-compatible store (MinIO in Docker). Same keys as the local folder.

    boto3 is synchronous, so every call runs in a thread (like LocalFolderStore does for disk work).
    The bucket itself is created by the minio-init container, not here.
    """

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
        if "\\" in key or any(p in ("", ".", "..") for p in parts):  # also catches a leading "/"
            raise ValueError("storage key must be a plain relative path")  # same idea as the folder store
        return key

    async def put(self, key: str, data: bytes) -> None:
        await asyncio.to_thread(self.client.put_object, Bucket=self.bucket, Key=self._key(key), Body=data)

    async def get(self, key: str) -> bytes:
        def read() -> bytes:
            response = self.client.get_object(Bucket=self.bucket, Key=self._key(key))
            return response["Body"].read()

        return await asyncio.to_thread(read)

    async def ping(self) -> None:
        await asyncio.to_thread(self.client.head_bucket, Bucket=self.bucket)
