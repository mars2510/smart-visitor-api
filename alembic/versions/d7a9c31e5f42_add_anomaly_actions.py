"""add monthly anomaly follow-up actions

Revision ID: d7a9c31e5f42
Revises: a1b2c3d4e5f6
Create Date: 2026-12-05 01:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d7a9c31e5f42"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "anomaly_actions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("identitas_pengunjung", sa.Integer(), nullable=False),
        sa.Column("periode_bulan", sa.String(length=7), nullable=False),
        sa.Column("skor_ki", sa.Float(), nullable=False),
        sa.Column("status_teguran", sa.String(), nullable=False),
        sa.Column("catatan", sa.Text(), nullable=False),
        sa.Column("actor_role", sa.String(), nullable=False),
        sa.Column("ditindak_oleh", sa.String(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["identitas_pengunjung"], ["pengunjung.id_pengunjung"]
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "identitas_pengunjung",
            "periode_bulan",
            name="uq_anomaly_action_visitor_month",
        ),
    )
    op.create_index(
        "ix_anomaly_actions_identitas_pengunjung",
        "anomaly_actions",
        ["identitas_pengunjung"],
    )
    op.create_index(
        "ix_anomaly_actions_periode_bulan",
        "anomaly_actions",
        ["periode_bulan"],
    )


def downgrade() -> None:
    op.drop_index("ix_anomaly_actions_periode_bulan", table_name="anomaly_actions")
    op.drop_index(
        "ix_anomaly_actions_identitas_pengunjung", table_name="anomaly_actions"
    )
    op.drop_table("anomaly_actions")
