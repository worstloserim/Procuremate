"""S3ObjectStore with a fake boto3 client (no MinIO needed), and the STORAGE_BACKEND choice."""
import io

import pytest

from app.core.wiring import build_store
from app.settings import get_settings
from app.storage.object_store import LocalFolderStore, S3ObjectStore


class FakeS3:
    """Just enough of the boto3 S3 client: put_object, get_object, head_bucket."""

    def __init__(self, bucket: str) -> None:
        self.bucket = bucket
        self.objects: dict[str, bytes] = {}

    def _check_bucket(self, bucket: str) -> None:
        if bucket != self.bucket:
            raise RuntimeError("NoSuchBucket")

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self._check_bucket(Bucket)
        self.objects[Key] = Body

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        self._check_bucket(Bucket)
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_bucket(self, *, Bucket: str) -> None:
        self._check_bucket(Bucket)


@pytest.mark.asyncio
async def test_put_then_get_returns_the_same_bytes():
    store = S3ObjectStore(FakeS3("docs"), "docs")
    await store.put("documents/abc/v1/policy.pdf", b"%PDF-1.7 data")
    assert await store.get("documents/abc/v1/policy.pdf") == b"%PDF-1.7 data"


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["../outside.txt", "documents/../../x", "/absolute.txt", "./x"])
async def test_a_key_cannot_leave_its_place(key):
    store = S3ObjectStore(FakeS3("docs"), "docs")
    with pytest.raises(ValueError):
        await store.put(key, b"x")


@pytest.mark.asyncio
async def test_ping_fails_when_the_bucket_is_missing():
    await S3ObjectStore(FakeS3("docs"), "docs").ping()  # bucket there: no error
    with pytest.raises(RuntimeError):
        await S3ObjectStore(FakeS3("docs"), "other").ping()


def test_default_backend_is_the_local_folder():
    settings = get_settings()
    assert settings.storage_backend == "local"
    assert isinstance(build_store(settings), LocalFolderStore)


def test_s3_backend_is_chosen_by_the_setting():
    settings = get_settings().model_copy(update={"storage_backend": "s3"})
    store = build_store(settings)  # boto3 builds a client without connecting
    assert isinstance(store, S3ObjectStore)
    assert store.bucket == settings.s3_bucket
