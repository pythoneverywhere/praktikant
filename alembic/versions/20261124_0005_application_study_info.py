"""Application study info: institution, course, direction

Revision ID: 20261124_0005
Revises: 20261108_0004
Create Date: 2026-11-24 00:00:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261124_0005"
down_revision: str | None = "20261108_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("institution", sa.String(length=255), nullable=True))
    op.add_column("applications", sa.Column("course", sa.String(length=32), nullable=True))
    op.add_column("applications", sa.Column("direction", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "direction")
    op.drop_column("applications", "course")
    op.drop_column("applications", "institution")
