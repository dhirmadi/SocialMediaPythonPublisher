"""Create pv2_image_catalog table (PUB-131).

One row per tenant and image path (tenant, folder, filename) with the full vision analysis,
the closed-choice labels, deterministic image features and the model, prompt and schema
versions. The SHA-256 is indexed so moved and duplicate images can be followed.

Revision ID: 007
Revises: 006
Create Date: 2026-12-16

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "007"
down_revision: str | None = "006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "pv2_image_catalog"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant", sa.String(128), nullable=False),
        sa.Column("folder", sa.String(512), nullable=False),
        sa.Column("filename", sa.String(512), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("size", sa.BigInteger, nullable=True),
        sa.Column("etag", sa.String(128), nullable=True),
        sa.Column("analysis", sa.JSON, nullable=True),
        sa.Column("location", sa.String(32), nullable=True),
        sa.Column("restraint", sa.String(32), nullable=True),
        sa.Column("tie_type", sa.String(32), nullable=True),
        sa.Column("rope_material", sa.String(32), nullable=True),
        sa.Column("pose_family", sa.String(32), nullable=True),
        sa.Column("framing", sa.String(32), nullable=True),
        sa.Column("colour_mode", sa.String(32), nullable=True),
        sa.Column("light_key", sa.String(32), nullable=True),
        sa.Column("intensity", sa.Integer, nullable=True),
        sa.Column("face_visible", sa.String(32), nullable=True),
        sa.Column("width", sa.Integer, nullable=True),
        sa.Column("height", sa.Integer, nullable=True),
        sa.Column("orientation", sa.String(16), nullable=True),
        sa.Column("dhash", sa.String(16), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=False), nullable=True),
        sa.Column("model_version", sa.String(64), nullable=True),
        sa.Column("prompt_version", sa.String(64), nullable=True),
        sa.Column("schema_version", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_category", sa.String(32), nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("sidecar_written", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant", "folder", "filename", name="uq_pv2_image_catalog_path"),
    )
    op.create_index("ix_pv2_image_catalog_sha256", TABLE, ["tenant", "sha256"])


def downgrade() -> None:
    op.drop_index("ix_pv2_image_catalog_sha256", table_name=TABLE)
    op.drop_table(TABLE)
