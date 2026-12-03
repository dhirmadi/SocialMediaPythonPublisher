"""Create pv2_caption_draft table (PUB-100).

One row per platform per generated caption draft, with the outcome filled in
when the operator publishes, regenerates, removes or deletes the image.

Revision ID: 006
Revises: 005
Create Date: 2026-12-03

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "006"
down_revision: str | None = "005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pv2_caption_draft",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant", sa.String(128), nullable=False),
        sa.Column("image_filename", sa.String(512), nullable=False),
        sa.Column("image_sha256", sa.String(128), nullable=True),
        sa.Column("platform", sa.String(64), nullable=False),
        sa.Column("draft_text", sa.Text, nullable=False),
        sa.Column("model_version", sa.String(64), nullable=True),
        sa.Column("angle", sa.String(64), nullable=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=True),
        sa.Column("published_text", sa.Text, nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_pv2_caption_draft_lookup",
        "pv2_caption_draft",
        ["tenant", "image_filename", "platform", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_pv2_caption_draft_lookup", table_name="pv2_caption_draft")
    op.drop_table("pv2_caption_draft")
