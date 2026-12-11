import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext


MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "f31a9d8c6b20_merge_visitors_by_phone.py"
)
SPEC = importlib.util.spec_from_file_location(
    "merge_visitors_by_phone_migration",
    MIGRATION_PATH,
)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)


class VisitorIdentityMigrationTests(unittest.TestCase):
    def test_merges_visitor_ids_and_keeps_approved_month_action(self):
        engine = sa.create_engine("sqlite:///:memory:")
        metadata = sa.MetaData()
        sa.Table(
            "pengunjung",
            metadata,
            sa.Column("id_pengunjung", sa.Integer, primary_key=True),
            sa.Column("nama", sa.String, nullable=False),
            sa.Column("alamat", sa.Text),
            sa.Column("telepon", sa.String),
        )
        sa.Table(
            "kunjungan",
            metadata,
            sa.Column("id_kunjungan", sa.String, primary_key=True),
            sa.Column("id_pengunjung", sa.Integer),
        )
        sa.Table(
            "anomaly_actions",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("identitas_pengunjung", sa.Integer, nullable=False),
            sa.Column("periode_bulan", sa.String(7), nullable=False),
            sa.Column("status_teguran", sa.String, nullable=False),
            sa.Column("updated_at", sa.DateTime),
            sa.Column("security_at", sa.DateTime),
        )
        metadata.create_all(engine)

        with engine.begin() as connection:
            connection.execute(
                sa.text(
                    "INSERT INTO pengunjung VALUES "
                    "(1, 'Ahmad', NULL, ' 081234 '), "
                    "(2, 'Ahmad Baru', 'Alamat', '081234'), "
                    "(3, 'Lain', NULL, NULL)"
                )
            )
            connection.execute(
                sa.text(
                    "INSERT INTO kunjungan VALUES "
                    "('jan-old', 1), ('jan-new', 2)"
                )
            )
            connection.execute(
                sa.text(
                    "INSERT INTO anomaly_actions VALUES "
                    "(1, 1, '2026-01', 'Sudah ditegur', '2026-02-01', NULL), "
                    "(2, 2, '2026-01', 'Menunggu persetujuan', '2026-01-15', "
                    "'2026-01-15'), "
                    "(3, 2, '2026-12', 'Menunggu persetujuan', '2026-12-10', "
                    "'2026-12-10')"
                )
            )

            migration_context = MigrationContext.configure(connection)
            with Operations.context(migration_context):
                MIGRATION.upgrade()

            visitors = connection.execute(
                sa.text(
                    "SELECT id_pengunjung, telepon FROM pengunjung "
                    "ORDER BY id_pengunjung"
                )
            ).all()
            visits = connection.execute(
                sa.text("SELECT id_pengunjung FROM kunjungan ORDER BY id_kunjungan")
            ).scalars().all()
            actions = connection.execute(
                sa.text(
                    "SELECT identitas_pengunjung, periode_bulan, status_teguran "
                    "FROM anomaly_actions ORDER BY periode_bulan"
                )
            ).all()

        self.assertEqual(visitors, [(1, "081234"), (3, None)])
        self.assertEqual(visits, [1, 1])
        self.assertEqual(
            actions,
            [
                (1, "2026-01", "Sudah ditegur"),
                (1, "2026-12", "Menunggu persetujuan"),
            ],
        )
        with self.assertRaises(sa.exc.IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    sa.text(
                        "INSERT INTO pengunjung "
                        "(id_pengunjung, nama, telepon) "
                        "VALUES (4, 'Duplicate', '081234')"
                    )
                )

        engine.dispose()


if __name__ == "__main__":
    unittest.main()
