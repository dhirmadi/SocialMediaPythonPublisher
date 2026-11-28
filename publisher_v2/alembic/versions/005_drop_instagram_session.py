"""Drop the pv2_instagram_session table (PUB-089).

The Instagram publisher was removed in PUB-089, so the session table is dead
weight. ``IF EXISTS`` keeps the upgrade safe on a database where the table is
already gone. The downgrade recreates the table exactly as revision 003
defined it.

Revision ID: 005
Revises: 004
Create Date: 2026-11-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "005"
down_revision: str | None = "004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pv2_instagram_session")


def downgrade() -> None:
    op.create_table(
        "pv2_instagram_session",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant", sa.String(128), nullable=False, unique=True),
        sa.Column("session_blob", sa.Text, nullable=False, server_default=""),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
