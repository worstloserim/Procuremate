"""Document management (design: Knowledge > Endpoints). Writes need knowledge_admin."""
import hashlib
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from ff_auth import UserPrincipal
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import auth
from app.core.wiring import ingest_queue, store
from app.db import get_session
from app.events.publisher import publish
from app.models import Document, DocumentAccess, DocumentVersion
from app.settings import get_settings

router = APIRouter(tags=["documents"])
admin_only = auth.require_role("knowledge_admin")

ROLE_KEY = re.compile(r"^[a-z_]{2,50}$")
SIGNATURES = {"pdf": b"%PDF", "docx": b"PK"}  # first bytes of real PDF and DOCX files


class AccessRequest(BaseModel):
    roles: list[str] = Field(min_length=1, max_length=20)


# ---------- helpers ----------

def _safe_name(filename: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)[:100] or "file"


def _check_file(filename: str, raw: bytes) -> str:
    file_type = Path(filename).suffix.lower().lstrip(".")
    if file_type not in {"pdf", "docx", "md", "txt"}:
        raise HTTPException(415, "Only PDF, DOCX, Markdown and TXT files are supported.")
    signature = SIGNATURES.get(file_type)
    if signature and not raw.startswith(signature):
        raise HTTPException(415, f"This does not look like a real .{file_type} file.")
    if file_type in {"md", "txt"}:
        try:
            raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(415, "Text files must be UTF-8.")
    return file_type


def _parse_roles(roles: list[str]) -> list[str]:
    clean = sorted({r.strip() for r in roles if r.strip()})
    if not clean or not all(ROLE_KEY.match(r) for r in clean):
        raise HTTPException(422, "Roles must be role keys such as: employee, auditor")
    return clean


async def _read_upload(file: UploadFile) -> bytes:
    limit = get_settings().max_upload_mb * 1024 * 1024
    raw = await file.read(limit + 1)
    if len(raw) > limit:
        raise HTTPException(413, f"Files can be at most {get_settings().max_upload_mb} MB.")
    return raw


async def _get_document(session: AsyncSession, document_id: uuid.UUID) -> Document:
    document = await session.get(Document, document_id)
    if document is None:
        raise HTTPException(404, "Document not found.")
    return document


async def _add_version(
    session: AsyncSession, document: Document, file: UploadFile, raw: bytes, user: UserPrincipal
) -> DocumentVersion:
    file_type = _check_file(file.filename or "", raw)
    sha = hashlib.sha256(raw).hexdigest()
    latest = await session.scalar(
        select(DocumentVersion).where(DocumentVersion.document_id == document.id)
        .order_by(DocumentVersion.version_number.desc())
    )
    if latest is not None and latest.file_sha256 == sha and latest.status in ("ready", "processing"):
        raise HTTPException(409, "This file is identical to the current version.")
    number = (latest.version_number + 1) if latest else 1
    version = DocumentVersion(
        document_id=document.id, version_number=number,
        original_filename=(file.filename or "file")[:255], file_type=file_type,
        storage_key=f"documents/{document.id}/v{number}/{_safe_name(file.filename or 'file')}",
        file_sha256=sha, file_size_bytes=len(raw), uploaded_by=user.user_id,
    )
    session.add(version)
    await session.flush()
    await store.put(version.storage_key, raw)  # storage down: error and rollback, no rows (design)
    publish(session, "document.uploaded", document_id=str(document.id), version_id=str(version.id),
            version=str(number), actor_id=str(user.user_id))
    return version


async def _view(session: AsyncSession, document: Document, with_versions: bool = False) -> dict:
    versions = (await session.scalars(
        select(DocumentVersion).where(DocumentVersion.document_id == document.id)
        .order_by(DocumentVersion.version_number.desc())
    )).all()
    roles = (await session.scalars(
        select(DocumentAccess.role_key).where(DocumentAccess.document_id == document.id)
    )).all()

    def version_view(v: DocumentVersion) -> dict:
        return {"version_id": str(v.id), "version": v.version_number, "status": v.status,
                "chunks": v.chunk_count, "error": v.error_message, "file": v.original_filename,
                "current": v.id == document.current_version_id,
                "uploaded_at": v.created_at.isoformat()}

    view = {
        "document_id": str(document.id), "title": document.title, "status": document.status,
        "allowed_roles": sorted(roles),
        "latest_version": version_view(versions[0]) if versions else None,
    }
    if with_versions:
        view["versions"] = [version_view(v) for v in versions]
    return view


# ---------- endpoints ----------

@router.post("/documents", status_code=202)
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    title: str = Form(..., min_length=1, max_length=255),
    allowed_roles: str = Form("employee"),  # comma separated role keys; design default: employee
    user: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    raw = await _read_upload(file)
    _check_file(file.filename or "", raw)  # fail fast before any row
    roles = _parse_roles(allowed_roles.split(","))
    document = Document(title=title.strip(), created_by=user.user_id)
    session.add(document)
    await session.flush()
    session.add_all([DocumentAccess(document_id=document.id, role_key=r) for r in roles])
    version = await _add_version(session, document, file, raw, user)
    await session.commit()
    background.add_task(ingest_queue.submit, version.id)  # runs after the 202 is sent
    return {"document_id": str(document.id), "version_id": str(version.id), "status": "processing"}


@router.post("/documents/{document_id}/versions", status_code=202)
async def upload_new_version(
    document_id: uuid.UUID,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    user: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """The old version keeps answering until the new one is ready (design)."""
    document = await _get_document(session, document_id)
    raw = await _read_upload(file)
    version = await _add_version(session, document, file, raw, user)
    await session.commit()
    background.add_task(ingest_queue.submit, version.id)
    return {"document_id": str(document.id), "version_id": str(version.id),
            "version": version.version_number, "status": "processing"}


@router.get("/documents")
async def list_documents(
    user: UserPrincipal = Depends(admin_only), session: AsyncSession = Depends(get_session)
) -> dict:
    documents = (await session.scalars(select(Document).order_by(Document.created_at.desc()))).all()
    return {"documents": [await _view(session, d) for d in documents]}


@router.get("/documents/{document_id}")
async def document_detail(
    document_id: uuid.UUID, user: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await _view(session, await _get_document(session, document_id), with_versions=True)


@router.post("/documents/{document_id}/retire")
async def retire_document(
    document_id: uuid.UUID, user: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Retired documents disappear from search at once; cached answers fail their check."""
    document = await _get_document(session, document_id)
    document.status = "retired"
    document.updated_at = func.now()
    publish(session, "document.retired", document_id=str(document.id), actor_id=str(user.user_id))
    await session.commit()
    return await _view(session, await _get_document(session, document_id))


@router.post("/documents/{document_id}/restore")
async def restore_document(
    document_id: uuid.UUID, user: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    document = await _get_document(session, document_id)
    if document.status != "retired" or document.current_version_id is None:
        raise HTTPException(422, "Only a retired document with a ready version can be restored.")
    document.status = "active"
    document.updated_at = func.now()
    publish(session, "document.restored", document_id=str(document.id), actor_id=str(user.user_id))
    await session.commit()
    return await _view(session, await _get_document(session, document_id))


@router.put("/documents/{document_id}/access")
async def change_access(
    document_id: uuid.UUID, body: AccessRequest, user: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Replace who can read the document. Takes effect on the next search."""
    document = await _get_document(session, document_id)
    roles = _parse_roles(body.roles)
    await session.execute(delete(DocumentAccess).where(DocumentAccess.document_id == document.id))
    session.add_all([DocumentAccess(document_id=document.id, role_key=r) for r in roles])
    publish(session, "document.access_changed", document_id=str(document.id),
            roles=",".join(roles), actor_id=str(user.user_id))
    await session.commit()
    return await _view(session, document)


@router.post("/documents/{document_id}/versions/{version_id}/reprocess", status_code=202)
async def reprocess_version(
    document_id: uuid.UUID, version_id: uuid.UUID, background: BackgroundTasks,
    user: UserPrincipal = Depends(admin_only), session: AsyncSession = Depends(get_session),
) -> dict:
    version = await session.get(DocumentVersion, version_id)
    if version is None or version.document_id != document_id:
        raise HTTPException(404, "Version not found.")
    if version.status != "failed":
        raise HTTPException(422, "Only a failed version can be processed again.")
    version.status = "processing"
    version.error_message = None
    await session.commit()
    background.add_task(ingest_queue.submit, version.id)
    return {"version_id": str(version.id), "status": "processing"}
