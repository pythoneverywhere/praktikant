"""Applications: deferred payment flag

Revision ID: 20261217_0009
Revises: 20261205_0008
Create Date: 2026-12-17 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261217_0009"
down_revision: str | None = "20261205_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "applications",
        sa.Column("pay_later", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("applications", "pay_later")
