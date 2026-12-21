"""Ingested documents, versions, extracted content, and download API endpoints."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import StorageNotFoundError
from app.db.session import get_db
from app.models.extraction import ExtractedContent
from app.models.ingestion import Document, DocumentVersion
from app.schemas.ingestion import (
    DocumentContentResponse,
    DocumentResponse,
    DocumentVersionResponse,
)
from app.storage.factory import get_storage_backend

router = APIRouter(prefix="/documents", tags=["documents"])


@router.get("", response_model=list[DocumentResponse])
def list_documents(
    sap_product_category: str | None = None,
    document_type: str | None = None,
    extraction_status: str | None = None,
    search: str | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[Document]:
    """List ingested documents with filtering and title/URL search."""
    stmt = select(Document).order_by(Document.updated_at.desc())
    if sap_product_category:
        stmt = stmt.where(Document.sap_product_category == sap_product_category)
    if document_type:
        stmt = stmt.where(Document.document_type == document_type)
    if extraction_status:
        stmt = stmt.where(Document.extraction_status == extraction_status)
    if search:
        pattern = f"%{search.strip()}%"
        stmt = stmt.where(Document.title.ilike(pattern) | Document.canonical_url.ilike(pattern))
    return list(db.scalars(stmt.offset(skip).limit(limit)).all())


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(document_id: uuid.UUID, db: Session = Depends(get_db)) -> Document:
    """Get metadata for a single document."""
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    return doc


@router.get("/{document_id}/versions", response_model=list[DocumentVersionResponse])
def list_document_versions(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> list[DocumentVersion]:
    """List all preserved versions of a document."""
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    stmt = (
        select(DocumentVersion)
        .where(DocumentVersion.document_id == document_id)
        .order_by(DocumentVersion.version_number.desc())
    )
    return list(db.scalars(stmt).all())


@router.get("/{document_id}/content", response_model=DocumentContentResponse)
def get_document_content(
    document_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    db: Session = Depends(get_db),
) -> DocumentContentResponse:
    """Return extracted text and sections for the current or specified document version."""
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")

    target_version_id = version_id or doc.current_version_id
    if target_version_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No document version found.")

    extracted = db.scalar(
        select(ExtractedContent)
        .options(selectinload(ExtractedContent.sections))
        .where(ExtractedContent.document_version_id == target_version_id)
    )
    if extracted is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Extracted content not available for this version.",
        )

    return DocumentContentResponse(
        document_id=doc.id,
        version_id=target_version_id,
        extractor_name=extracted.extractor_name,
        extractor_version=extracted.extractor_version,
        title=extracted.title,
        language=extracted.language,
        summary=extracted.summary,
        full_text=extracted.full_text,
        word_count=extracted.word_count,
        char_count=extracted.char_count,
        metadata_json=extracted.metadata_json,
        extracted_at=extracted.extracted_at,
        sections=extracted.sections,
    )


@router.get("/{document_id}/download")
def download_document(
    document_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    db: Session = Depends(get_db),
) -> Response:
    """Download the original preserved binary file from storage."""
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")

    target_version_id = version_id or doc.current_version_id
    if target_version_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No document version found.")

    version = db.scalar(
        select(DocumentVersion).where(
            DocumentVersion.id == target_version_id,
            DocumentVersion.document_id == doc.id,
        )
    )
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document version not found.")

    storage = get_storage_backend()
    try:
        content = storage.read(version.raw_storage_key)
    except StorageNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored file not found.") from exc

    filename = version.raw_storage_key.split("/")[-1] or f"document_v{version.version_number}"
    return Response(
        content=content,
        media_type=version.mime_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

