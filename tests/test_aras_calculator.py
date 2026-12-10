import unittest
from datetime import datetime, timezone

from app.services.aras.aras_calculator import calculate_aras


class ArasCalculatorTests(unittest.TestCase):
    def test_aggregates_monthly_visit_scores_before_calculation(self):
        visits = [
            {
                "id_pengunjung": 10,
                "nama": "Pengunjung A",
                "nomor_telepon": "081234",
                "kode_qr": "QR-1",
                "tipe_kunjungan": "Vendor",
                "check_in_time": datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc),
                "check_out_time": datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc),
                "jumlah_lokasi": 1,
            },
            {
                "id_pengunjung": 10,
                "nama": "Pengunjung A",
                "nomor_telepon": "081234",
                "kode_qr": "QR-2",
                "tipe_kunjungan": "Tamu Umum",
                "check_in_time": datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc),
                "check_out_time": None,
                "jumlah_lokasi": 3,
            },
        ]

        result = calculate_aras(visits)

        self.assertEqual(len(result), 1)
        visitor = result[0]
        self.assertEqual(visitor["frekuensi"], 2)
        self.assertEqual(visitor["kriteria"], {
            "C1": 3.5,
            "C2": 4.0,
            "C3": 1.0,
            "C4": 3.0,
            "C5": 3.0,
        })
        self.assertEqual(visitor["kode_qr"], "QR-2")
        self.assertGreaterEqual(visitor["skor_anomali"], 0)
        self.assertLessEqual(visitor["skor_anomali"], 1)

    def test_lainnya_has_no_location_penalty(self):
        visitor = calculate_aras(
            [
                {
                    "id_pengunjung": 11,
                    "nama": "Kurir",
                    "tipe_kunjungan": "Lainnya",
                    "check_in_time": datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc),
                    "check_out_time": datetime(2026, 11, 1, 4, 0, tzinfo=timezone.utc),
                    "jumlah_lokasi": 0,
                }
            ]
        )[0]

        self.assertEqual(visitor["kriteria"]["C5"], 1.0)

    def test_normal_visitor_has_no_anomaly_explanation(self):
        visitor = calculate_aras(
            [
                {
                    "id_pengunjung": 12,
                    "nama": "Pengunjung Normal",
                    "tipe_kunjungan": "Kedinasan",
                    "check_in_time": datetime(2026, 11, 1, 2, 0, tzinfo=timezone.utc),
                    "check_out_time": datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc),
                    "jumlah_lokasi": 1,
                }
            ]
        )[0]

        self.assertEqual(visitor["status"], "Normal")
        self.assertEqual(visitor["keterangan"], "-")


if __name__ == "__main__":
    unittest.main()
