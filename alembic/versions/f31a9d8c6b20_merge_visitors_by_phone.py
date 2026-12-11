"""merge visitor identities by phone

Revision ID: f31a9d8c6b20
Revises: e2c51a7d84f0
Create Date: 2026-12-10 22:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f31a9d8c6b20"
down_revision: Union[str, Sequence[str], None] = "e2c51a7d84f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _merge_duplicate_visitors(connection) -> None:
    metadata = sa.MetaData()
    visitors = sa.Table("pengunjung", metadata, autoload_with=connection)
    visits = sa.Table("kunjungan", metadata, autoload_with=connection)
    actions = sa.Table("anomaly_actions", metadata, autoload_with=connection)

    visitor_rows = connection.execute(
        sa.select(visitors.c.id_pengunjung, visitors.c.telepon, visitors.c.alamat)
        .where(visitors.c.telepon.is_not(None))
        .order_by(visitors.c.id_pengunjung)
    ).mappings()

    visitors_by_phone: dict[str, list[dict]] = {}
    for row in visitor_rows:
        phone = (row["telepon"] or "").strip()
        if not phone:
            connection.execute(
                sa.update(visitors)
                .where(visitors.c.id_pengunjung == row["id_pengunjung"])
                .values(telepon=None)
            )
            continue

        visitors_by_phone.setdefault(phone, []).append(dict(row))

    for phone, matching_visitors in visitors_by_phone.items():
        visitor_ids = [row["id_pengunjung"] for row in matching_visitors]
        canonical_id = visitor_ids[0]
        canonical = matching_visitors[0]

        values = {"telepon": phone}
        if not canonical["alamat"]:
            values["alamat"] = next(
                (row["alamat"] for row in matching_visitors if row["alamat"]),
                None,
            )
        connection.execute(
            sa.update(visitors)
            .where(visitors.c.id_pengunjung == canonical_id)
            .values(**values)
        )

        if len(visitor_ids) == 1:
            continue

        duplicate_ids = visitor_ids[1:]
        connection.execute(
            sa.update(visits)
            .where(visits.c.id_pengunjung.in_(duplicate_ids))
            .values(id_pengunjung=canonical_id)
        )

        action_rows = connection.execute(
            sa.select(actions)
            .where(actions.c.identitas_pengunjung.in_(visitor_ids))
            .order_by(actions.c.id)
        ).mappings()
        actions_by_month: dict[str, list[dict]] = {}
        for action in action_rows:
            actions_by_month.setdefault(action["periode_bulan"], []).append(
                dict(action)
            )

        for month_actions in actions_by_month.values():
            approved = [
                action
                for action in month_actions
                if action["status_teguran"] == "Sudah ditegur"
            ]
            candidates = approved or month_actions
            winner = max(
                candidates,
                key=lambda action: (
                    str(action.get("updated_at") or action.get("security_at") or ""),
                    action["id"],
                ),
            )
            duplicate_action_ids = [
                action["id"]
                for action in month_actions
                if action["id"] != winner["id"]
            ]
            if duplicate_action_ids:
                connection.execute(
                    sa.delete(actions).where(actions.c.id.in_(duplicate_action_ids))
                )
            if winner["identitas_pengunjung"] != canonical_id:
                connection.execute(
                    sa.update(actions)
                    .where(actions.c.id == winner["id"])
                    .values(identitas_pengunjung=canonical_id)
                )

        connection.execute(
            sa.delete(visitors).where(visitors.c.id_pengunjung.in_(duplicate_ids))
        )


def upgrade() -> None:
    connection = op.get_bind()
    _merge_duplicate_visitors(connection)
    op.create_index(
        "uq_pengunjung_telepon_nonempty",
        "pengunjung",
        ["telepon"],
        unique=True,
        postgresql_where=sa.text("telepon IS NOT NULL AND telepon <> ''"),
        sqlite_where=sa.text("telepon IS NOT NULL AND telepon <> ''"),
    )


def downgrade() -> None:
    op.drop_index("uq_pengunjung_telepon_nonempty", table_name="pengunjung")
