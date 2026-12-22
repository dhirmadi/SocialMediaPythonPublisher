"""Add last_published_at to pv2_image_catalog (PUB-133).

When the bytes of a catalogued image were last published. The flow-aware pick reads it as the
publish history, keyed by SHA-256 on the catalog rows.

Revision ID: 008
Revises: 007
Create Date: 2026-12-17

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "008"
down_revision: str | None = "007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "pv2_image_catalog"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("last_published_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column(TABLE, "last_published_at")
