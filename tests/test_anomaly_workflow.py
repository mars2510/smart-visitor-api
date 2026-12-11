import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.api.v1.endpoints import admin as admin_endpoints
from app.api.v1.endpoints.mobile import (
    MAIN_POS_ID,
    StatusRequest,
    _visitor_anomaly,
    _visitor_anomaly_for_month,
    get_mobile_visitor_anomaly,
    update_mobile_status,
)
from app.models.anomaly_action import AnomalyAction
from app.services.anomaly_service import month_bounds


class _Scalars:
    def __init__(self, value):
        self.value = value

    def first(self):
        return self.value

    def all(self):
        return self.value if isinstance(self.value, list) else [self.value]


class _Result:
    def __init__(self, value):
        self.value = value

    def scalars(self):
        return _Scalars(self.value)


class _Session:
    def __init__(self, action=None):
        self.action = action
        self.added = []

    async def execute(self, _statement):
        return _Result(self.action)

    def add(self, value):
        self.added.append(value)

    async def commit(self):
        pass


class AnomalyWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def _visit(self):
        return SimpleNamespace(
            id_kunjungan="visit-1",
            id_pengunjung=42,
            created_at=datetime.now(timezone.utc),
            status="DRAFT",
            check_in_time=None,
        )

    def _security_user(self):
        return SimpleNamespace(
            peran="security",
            id_pos=MAIN_POS_ID,
            id_pengguna=7,
            nama="Security Pos 1",
        )

    def test_month_bounds_use_western_indonesia_time(self):
        start, end = month_bounds("2026-11")

        self.assertEqual(start.isoformat(), "2026-10-31T17:00:00+00:00")
        self.assertEqual(end.isoformat(), "2026-11-30T17:00:00+00:00")

    def test_month_bounds_reject_invalid_periods(self):
        with self.assertRaises(ValueError):
            month_bounds("2026-13")

    async def test_unapproved_historical_anomaly_is_returned(self):
        db = _Session(
            SimpleNamespace(
                status_teguran="Menunggu persetujuan",
                catatan_security="Sudah diberi arahan",
                security_by="Security Pos 1",
            )
        )
        calculated = [
            {
                "identitas_pengunjung": 42,
                "status": "Anomali",
                "keterangan": "Durasi kunjungan terlalu lama",
                "skor_anomali": 0.62,
            }
        ]

        with patch(
            "app.api.v1.endpoints.mobile.calculate_monthly_anomalies",
            new=AsyncMock(return_value=calculated),
        ) as calculate:
            result = await _visitor_anomaly_for_month(42, "2026-01", db)

        calculate.assert_awaited_once_with("2026-01", db)
        self.assertEqual(result["bulan"], "2026-01")
        self.assertEqual(result["alasan"], "Durasi kunjungan terlalu lama")
        self.assertEqual(result["catatan_security"], "Sudah diberi arahan")

    async def test_january_anomaly_is_found_after_newer_normal_month(self):
        january = datetime(2026, 1, 15, tzinfo=timezone.utc)
        november = datetime(2026, 11, 15, tzinfo=timezone.utc)
        all_visits = SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: [january, november])
        )
        db = SimpleNamespace(execute=AsyncMock(return_value=all_visits))
        january_anomaly = {"bulan": "2026-01", "alasan": "Anomali Januari"}

        with patch(
            "app.api.v1.endpoints.mobile._visitor_anomaly_for_month",
            new=AsyncMock(side_effect=[None, january_anomaly]),
        ) as find_month:
            result = await _visitor_anomaly(42, db)

        self.assertEqual(result, january_anomaly)
        self.assertEqual(
            [call.args[1] for call in find_month.await_args_list],
            ["2026-11", "2026-01"],
        )

    async def test_home_detail_can_load_anomaly_without_scanning(self):
        visitor = SimpleNamespace(id_pengunjung=42)
        visit = SimpleNamespace(id_kunjungan="visit-1")
        anomaly = {
            "bulan": "2026-01",
            "alasan": "Durasi kunjungan terlalu lama",
            "skor": 0.62,
            "status_teguran": "Belum ditegur",
            "catatan_security": "",
            "security_by": "",
        }

        with (
            patch(
                "app.api.v1.endpoints.mobile._load_visit",
                new=AsyncMock(return_value=(visit, visitor, None)),
            ),
            patch(
                "app.api.v1.endpoints.mobile._visitor_anomaly",
                new=AsyncMock(return_value=anomaly),
            ),
        ):
            result = await get_mobile_visitor_anomaly(
                "BC-1",
                self._security_user(),
                _Session(),
            )

        self.assertEqual(result["data"], anomaly)
        self.assertEqual(result["id_kunjungan"], "visit-1")

    async def test_admin_approved_anomaly_is_no_longer_flagged(self):
        db = _Session(SimpleNamespace(status_teguran="Sudah ditegur"))
        calculated = [
            {
                "identitas_pengunjung": 42,
                "status": "Anomali",
                "keterangan": "Durasi kunjungan terlalu lama",
                "skor_anomali": 0.62,
            }
        ]

        with patch(
            "app.api.v1.endpoints.mobile.calculate_monthly_anomalies",
            new=AsyncMock(return_value=calculated),
        ):
            result = await _visitor_anomaly_for_month(42, "2026-01", db)

        self.assertIsNone(result)

    async def test_regular_checkin_is_blocked_for_unapproved_anomaly(self):
        visit = self._visit()
        db = _Session()
        anomaly = {
            "bulan": "2026-01",
            "alasan": "Durasi kunjungan terlalu lama",
            "skor": 0.62,
        }

        with (
            patch(
                "app.api.v1.endpoints.mobile._load_visit",
                new=AsyncMock(return_value=(visit, None, None)),
            ),
            patch(
                "app.api.v1.endpoints.mobile._visitor_anomaly",
                new=AsyncMock(return_value=anomaly),
            ),
        ):
            with self.assertRaises(HTTPException) as raised:
                await update_mobile_status(
                    StatusRequest(barcode="BC-1", action="checkin_main"),
                    self._security_user(),
                    db,
                )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(visit.status, "DRAFT")

    async def test_anomaly_entry_creates_pending_review_and_checks_in(self):
        visit = self._visit()
        db = _Session()
        month = "2026-01"
        anomaly = {
            "bulan": month,
            "alasan": "Durasi kunjungan terlalu lama",
            "skor": 0.62,
        }

        with (
            patch(
                "app.api.v1.endpoints.mobile._load_visit",
                new=AsyncMock(return_value=(visit, None, None)),
            ),
            patch(
                "app.api.v1.endpoints.mobile._visitor_anomaly_for_month",
                new=AsyncMock(return_value=anomaly),
            ),
        ):
            response = await update_mobile_status(
                StatusRequest(
                    barcode="BC-1",
                    action="checkin_anomaly_main",
                    anomaly_month=month,
                    catatan_security="Sudah ditegur dan diberi arahan.",
                ),
                self._security_user(),
                db,
            )

        action = next(value for value in db.added if isinstance(value, AnomalyAction))
        self.assertEqual(response["status"], "success")
        self.assertEqual(visit.status, "DALAM_KUNJUNGAN")
        self.assertEqual(action.status_teguran, "Menunggu persetujuan")
        self.assertEqual(action.catatan_security, "Sudah ditegur dan diberi arahan.")

    async def test_pending_security_review_is_visible_in_entry_month(self):
        selected_month_row = {
            "identitas_pengunjung": 10,
            "periode_bulan": "2026-12",
            "status": "Normal",
            "skor_anomali": 0.4,
            "nama": "Pengunjung Bulan Ini",
        }
        pending_review = {
            "identitas_pengunjung": 42,
            "periode_bulan": "2026-11",
            "entry_month": "2026-12",
            "status": "Anomali",
            "skor_anomali": 0.62,
            "nama": "Pengunjung Bulan Lalu",
        }

        with (
            patch.object(
                admin_endpoints,
                "_get_month_anomalies",
                new=AsyncMock(return_value=[selected_month_row]),
            ),
            patch.object(
                admin_endpoints,
                "_get_pending_security_anomalies",
                new=AsyncMock(return_value=[pending_review]),
            ),
        ):
            result = await admin_endpoints.get_anomalies(
                "2026-12",
                SimpleNamespace(peran="admin"),
                _Session(),
            )

        self.assertIn(pending_review, result)
        self.assertIn(selected_month_row, result)

    async def test_pending_review_uses_security_visit_qr_and_replaces_month_row(self):
        action = SimpleNamespace(
            identitas_pengunjung=42,
            periode_bulan="2026-01",
            security_visit_id="visit-october",
            security_at=datetime(2026, 10, 10, tzinfo=timezone.utc),
        )
        visit = SimpleNamespace(
            id_kunjungan="visit-october",
            id_pengunjung=42,
            kode_qr="QR-OCTOBER",
            check_in_time=datetime(2026, 10, 10, tzinfo=timezone.utc),
        )
        visitor = SimpleNamespace(nama="Ahmad", telepon="08123456789")
        source_row = {
            "identitas_pengunjung": 42,
            "periode_bulan": "2026-01",
            "status": "Normal",
            "status_teguran": "Menunggu persetujuan",
            "kode_qr": "QR-JANUARY",
            "nama": "Ahmad",
            "skor_anomali": 0.62,
        }
        selected_month_row = {
            "identitas_pengunjung": 42,
            "periode_bulan": "2026-10",
            "status": "Normal",
            "status_teguran": "Belum ditegur",
            "kode_qr": "QR-OCTOBER",
            "nama": "Ahmad",
            "skor_anomali": 0.4,
        }
        db = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    SimpleNamespace(scalars=lambda: _Scalars([action])),
                    SimpleNamespace(first=lambda: (visit, visitor)),
                ]
            )
        )

        with (
            patch.object(
                admin_endpoints,
                "_get_month_anomalies",
                new=AsyncMock(side_effect=[[selected_month_row], [source_row]]),
            ),
        ):
            result = await admin_endpoints.get_anomalies(
                "2026-10",
                SimpleNamespace(peran="admin"),
                db,
            )

        ahmad_rows = [item for item in result if item["identitas_pengunjung"] == 42]
        self.assertEqual(len(ahmad_rows), 1)
        self.assertEqual(ahmad_rows[0]["kode_qr"], "QR-OCTOBER")
        self.assertEqual(ahmad_rows[0]["entry_month"], "2026-10")
        self.assertEqual(ahmad_rows[0]["periode_bulan"], "2026-01")
        self.assertEqual(ahmad_rows[0]["status_teguran"], "Menunggu persetujuan")
        self.assertEqual(ahmad_rows[0]["status"], "Anomali")
        self.assertTrue(ahmad_rows[0]["is_anomaly"])

    async def test_pending_entry_from_december_does_not_duplicate_january_row(self):
        action = SimpleNamespace(
            identitas_pengunjung=42,
            periode_bulan="2026-01",
            security_visit_id="visit-december",
            security_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
        )
        visit = SimpleNamespace(
            id_kunjungan="visit-december",
            id_pengunjung=42,
            kode_qr="QR-DECEMBER",
            check_in_time=datetime(2026, 12, 10, tzinfo=timezone.utc),
        )
        visitor = SimpleNamespace(nama="Ahmad", telepon="08123456789")
        source_row = {
            "identitas_pengunjung": 42,
            "periode_bulan": "2026-01",
            "status": "Anomali",
            "status_teguran": "Menunggu persetujuan",
            "kode_qr": "QR-JANUARY",
            "nama": "Ahmad",
            "skor_anomali": 0.62,
        }
        db = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    SimpleNamespace(scalars=lambda: _Scalars([action])),
                    SimpleNamespace(first=lambda: (visit, visitor)),
                ]
            )
        )

        with patch.object(
            admin_endpoints,
            "_get_month_anomalies",
            new=AsyncMock(side_effect=[[source_row], [source_row]]),
        ):
            result = await admin_endpoints.get_anomalies(
                "2026-01",
                SimpleNamespace(peran="admin"),
                db,
            )

        ahmad_rows = [item for item in result if item["identitas_pengunjung"] == 42]
        self.assertEqual(len(ahmad_rows), 1)
        self.assertEqual(ahmad_rows[0]["kode_qr"], "QR-JANUARY")


if __name__ == "__main__":
    unittest.main()
