import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Claim(Timestamps, Base):
    __tablename__ = "claims"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="submitted")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)
    original_filename: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    # Relative to settings.upload_dir so the storage root can move (S3 later).
    storage_path: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Timestamps, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index(
            "ix_jobs_queued_kind",
            "kind",
            "next_retry_at",
            "id",
            postgresql_where=text("status = 'queued'"),
        ),
        # Serves _REAP_EXHAUSTED and _CLAIM_EXPIRED in app/jobs/postgres.py (migration 0005).
        Index(
            "ix_jobs_running_lease",
            "kind",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    next_retry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    input_sha256: Mapped[str] = mapped_column(String(64))
    last_error: Mapped[str | None] = mapped_column(Text)
    # Machine-readable code (app.error_codes). The worker stores the same safe code in last_error,
    # never a provider message (it may contain OCR text, paths or personal data).
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    # Small summary only. Extraction output lives in extraction_results.
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ExtractionResult(Base):
    """One saved document-ai output ({extraction, review, timing}) per succeeded extract job.

    Rows are never updated. A re-run adds a row; the API shows the row of the latest extract job."""

    __tablename__ = "extraction_results"
    __table_args__ = (
        Index("ix_extraction_results_reuse", "input_sha256", "document_ai_version", "id"),
        UniqueConstraint("job_id", name="uq_extraction_results_job_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    # jobs.run_id of the job that saved this row.
    extraction_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    input_sha256: Mapped[str] = mapped_column(String(64))
    extraction_schema_version: Mapped[str] = mapped_column(String(64))
    review_schema_version: Mapped[str] = mapped_column(String(64))
    # document-ai commit that produced the JSON, or "mock".
    document_ai_version: Mapped[str] = mapped_column(String(64))
    # Set when the JSON was copied from an earlier row (same input_sha256 + document_ai_version)
    # instead of running document-ai again. The JSON then keeps that row's document/run ids.
    reused_from_id: Mapped[int | None] = mapped_column(ForeignKey("extraction_results.id"))
    extraction: Mapped[dict[str, Any]] = mapped_column(JSONB)
    review: Mapped[dict[str, Any]] = mapped_column(JSONB)
    timing: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
