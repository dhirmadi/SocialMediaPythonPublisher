"""SQLAlchemy ORM models for Publisher V2.

All tables use the ``pv2_`` prefix to avoid collisions with the orchestrator
tables in the shared Postgres instance.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Shared declarative base for all Publisher V2 tables."""


class CaptionHistory(Base):
    """Persisted caption history for anti-repetition and analytics."""

    __tablename__ = "pv2_caption_history"

    # Integer for SQLite compat in tests; Alembic migration uses BigInteger for Postgres.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant: Mapped[str] = mapped_column(String(128), nullable=False)
    platform: Mapped[str] = mapped_column(String(64), nullable=False)
    caption_text: Mapped[str] = mapped_column(Text, nullable=False)
    image_filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    image_sha256: Mapped[str | None] = mapped_column(String(128), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    caption_source: Mapped[str] = mapped_column(String(32), nullable=False, default="ai_generated")
    was_truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    original_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # PUB-051: the content-angle key the caption was written under; NULL for rows
    # written before migration 004 (the rotation treats those as "never used").
    angle: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_pv2_caption_history_lookup", "tenant", "platform", created_at.desc()),)

    def __repr__(self) -> str:
        """Return a debug representation with the caption's length, not its text."""
        return (
            f"<CaptionHistory(id={self.id}, tenant={self.tenant!r}, "
            f"platform={self.platform!r}, len={len(self.caption_text)})>"
        )


class CaptionDraft(Base):
    """One generated caption draft per platform and what the operator did with it (PUB-100).

    ``outcome`` stays NULL while the draft is open; it becomes ``published_unedited``,
    ``published_edited``, ``superseded``, ``removed`` or ``deleted``.
    """

    __tablename__ = "pv2_caption_draft"

    # BigInteger in Postgres; INTEGER in SQLite so the PK autoincrements in tests.
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    tenant: Mapped[str] = mapped_column(String(128), nullable=False)
    image_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    image_sha256: Mapped[str | None] = mapped_column(String(128), nullable=True)
    platform: Mapped[str] = mapped_column(String(64), nullable=False)
    draft_text: Mapped[str] = mapped_column(Text, nullable=False)
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    angle: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    published_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_pv2_caption_draft_lookup", "tenant", "image_filename", "platform", created_at.desc()),)

    def __repr__(self) -> str:
        """Return a debug representation with the draft's length, not its text."""
        return (
            f"<CaptionDraft(id={self.id}, tenant={self.tenant!r}, platform={self.platform!r}, "
            f"outcome={self.outcome!r}, len={len(self.draft_text)})>"
        )


class ImageCatalog(Base):
    """One catalogued image per tenant and path (PUB-131).

    ``folder`` is the storage key prefix without leading or trailing slashes. ``status`` is
    ``ok``, ``empty_reply``, ``refused`` or ``failed``; ``attempts`` counts runs that did not
    end ``ok``. ``dhash`` is the 64-bit difference hash as 16 hex characters.
    """

    __tablename__ = "pv2_image_catalog"

    # BigInteger in Postgres; INTEGER in SQLite so the PK autoincrements in tests.
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    tenant: Mapped[str] = mapped_column(String(128), nullable=False)
    folder: Mapped[str] = mapped_column(String(512), nullable=False)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    etag: Mapped[str | None] = mapped_column(String(128), nullable=True)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    location: Mapped[str | None] = mapped_column(String(32), nullable=True)
    restraint: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tie_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rope_material: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pose_family: Mapped[str | None] = mapped_column(String(32), nullable=True)
    framing: Mapped[str | None] = mapped_column(String(32), nullable=True)
    colour_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    light_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    intensity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    face_visible: Mapped[str | None] = mapped_column(String(32), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    orientation: Mapped[str | None] = mapped_column(String(16), nullable=True)
    dhash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    schema_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sidecar_written: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # PUB-133: when this image's bytes were last published (any platform succeeded).
    last_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("tenant", "folder", "filename", name="uq_pv2_image_catalog_path"),
        Index("ix_pv2_image_catalog_sha256", "tenant", "sha256"),
    )

    def __repr__(self) -> str:
        """Return a debug representation keyed on tenant, path and status (never the analysis)."""
        return (
            f"<ImageCatalog(tenant={self.tenant!r}, folder={self.folder!r}, "
            f"filename={self.filename!r}, status={self.status!r})>"
        )


class PublishRecord(Base):
    """Per-tenant, per-content-hash, per-platform publish state and lease (#85).

    ``status`` lifecycle: leased → unknown (just before the send) → published |
    failed | unknown. ``failed`` (certainly not delivered) rows are re-leasable;
    ``unknown`` (possibly delivered: a timeout, a lost connection, or a run that
    died while sending) are never retried automatically.
    """

    __tablename__ = "pv2_publish_record"

    # Integer for SQLite compat in tests; Alembic migration uses BigInteger for Postgres.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant: Mapped[str] = mapped_column(String(128), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    platform: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="leased")
    post_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    leased_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("tenant", "content_hash", "platform", name="uq_pv2_publish_record_key"),
        Index("ix_pv2_publish_record_lookup", "tenant", "content_hash"),
    )

    def __repr__(self) -> str:
        """Return a debug representation keyed on tenant, hash prefix and platform."""
        return (
            f"<PublishRecord(tenant={self.tenant!r}, hash={self.content_hash[:12]!r}, "
            f"platform={self.platform!r}, status={self.status!r})>"
        )
