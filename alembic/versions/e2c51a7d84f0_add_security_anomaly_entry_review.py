"""add security anomaly entry review

Revision ID: e2c51a7d84f0
Revises: d7a9c31e5f42
Create Date: 2026-12-05 11:53:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e2c51a7d84f0"
down_revision: Union[str, Sequence[str], None] = "d7a9c31e5f42"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "anomaly_actions",
        sa.Column("catatan_security", sa.Text(), nullable=True),
    )
    op.add_column(
        "anomaly_actions",
        sa.Column("security_by", sa.String(), nullable=True),
    )
    op.add_column(
        "anomaly_actions",
        sa.Column("security_visit_id", sa.String(), nullable=True),
    )
    op.create_foreign_key(
        "fk_anomaly_actions_security_visit_id_kunjungan",
        "anomaly_actions",
        "kunjungan",
        ["security_visit_id"],
        ["id_kunjungan"],
    )
    op.add_column(
        "anomaly_actions",
        sa.Column("security_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("anomaly_actions", "security_at")
    op.drop_constraint(
        "fk_anomaly_actions_security_visit_id_kunjungan",
        "anomaly_actions",
        type_="foreignkey",
    )
    op.drop_column("anomaly_actions", "security_visit_id")
    op.drop_column("anomaly_actions", "security_by")
    op.drop_column("anomaly_actions", "catatan_security")
