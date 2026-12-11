import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.models.visit import Visit
from app.services.visit_service import VisitService


class VisitServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_registration_reuses_visitor_by_phone(self):
        visitor = SimpleNamespace(id_pengunjung=42)
        db = SimpleNamespace(
            flush=AsyncMock(),
            commit=AsyncMock(),
            refresh=AsyncMock(),
        )

        with patch("app.services.visit_service.VisitRepository") as repository_type:
            repository = repository_type.return_value
            repository.get_visitor_by_phone = AsyncMock(return_value=visitor)
            repository.create_visit = AsyncMock()
            repository.create_destination = AsyncMock()

            visit = await VisitService(db).register_visit(
                {
                    "nama": "Ahmad Updated",
                    "telepon": "08123456789",
                    "status_kunjungan": "Tamu Umum",
                }
            )

        repository.get_visitor_by_phone.assert_awaited_once_with("08123456789")
        repository.get_visitor_by_name_phone.assert_not_called()
        self.assertEqual(visit.id_pengunjung, visitor.id_pengunjung)
        self.assertIsInstance(visit, Visit)


if __name__ == "__main__":
    unittest.main()
