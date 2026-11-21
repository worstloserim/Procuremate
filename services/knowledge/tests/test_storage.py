import pytest

from app.storage.object_store import LocalFolderStore


@pytest.mark.asyncio
async def test_put_then_get_returns_the_same_bytes(tmp_path):
    store = LocalFolderStore(tmp_path)
    await store.put("documents/abc/v1/policy.pdf", b"%PDF-1.7 data")
    assert await store.get("documents/abc/v1/policy.pdf") == b"%PDF-1.7 data"


@pytest.mark.asyncio
async def test_a_key_cannot_leave_the_storage_folder(tmp_path):
    store = LocalFolderStore(tmp_path / "files")
    with pytest.raises(ValueError):
        await store.put("../outside.txt", b"x")
