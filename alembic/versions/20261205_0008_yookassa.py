"""Payments: T-Bank -> YooKassa

Revision ID: 20261205_0008
Revises: 20261130_0007
Create Date: 2026-12-05 12:00:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261205_0008"
down_revision: str | None = "20261130_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("refund_id", sa.String(length=64), nullable=True))
    op.drop_column("payments", "sbp_payload")
    op.drop_column("payments", "sbp_qr_svg")
    op.alter_column("payments", "provider", server_default="yookassa")
    op.alter_column("payments", "status", server_default="creating")


def downgrade() -> None:
    op.alter_column("payments", "status", server_default="CREATING")
    op.alter_column("payments", "provider", server_default="tbank")
    op.add_column("payments", sa.Column("sbp_qr_svg", sa.Text(), nullable=True))
    op.add_column("payments", sa.Column("sbp_payload", sa.Text(), nullable=True))
    op.drop_column("payments", "refund_id")
