from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from typing import Any


# ============================================================
# KONFIGURASI BOBOT KRITERIA
# ============================================================
# Bobot menyatakan pengaruh relatif setiap kriteria terhadap nilai ARAS.
# C4 diberi bobot terbesar karena durasi panjang merupakan indikator penting,
# disusul waktu kedatangan, frekuensi, jumlah lokasi, dan jenis tamu.
# Jumlah seluruh bobot wajib 1.00 agar kontribusi tetap mudah dibandingkan.
BOBOT_KRITERIA = {
    "C1": 0.10,  # Jenis tamu
    "C2": 0.25,  # Waktu kedatangan
    "C3": 0.20,  # Frekuensi kunjungan dalam bulan terpilih
    "C4": 0.30,  # Durasi kunjungan
    "C5": 0.15,  # Jumlah lokasi pos tujuan
}

# Alternatif optimal (A0) adalah acuan pembagi fungsi optimalitas.
# Nilai C1=4 dan kriteria lainnya=5 mengikuti skala dan arahan kebutuhan.
ALTERNATIF_OPTIMAL = {"C1": 4.0, "C2": 5.0, "C3": 5.0, "C4": 5.0, "C5": 5.0}

# Ambang status memakai Ki hasil rasio fungsi optimalitas terhadap A0.
AMBANG_ANOMALI = 0.50
WIB = timezone(timedelta(hours=7))


def _jenis_tamu_score(jenis: Any) -> float:
    """Mengubah kategori yang tersimpan di database menjadi skor C1."""
    value = str(jenis or "").strip().lower()
    if "kedinas" in value or value in {"dinas", "pemerintah"}:
        return 1.0
    if "supplier" in value or "pemasok" in value:
        return 2.0
    if "vendor" in value or "kurir" in value or "ojol" in value or "ekspedisi" in value:
        return 3.0
    if value in {"lainnya", "lain", "other"} or "lainnya" in value:
        return 3.0
    if "umum" in value or "tamu" in value:
        return 4.0
    return 4.0


def _is_lainnya(jenis: Any) -> bool:
    value = str(jenis or "").strip().lower()
    return (
        value in {"lainnya", "lain", "other"}
        or "kurir" in value
        or "ojol" in value
        or "ekspedisi" in value
    )


def _as_wib(value: datetime) -> datetime:
    """Menafsirkan waktu tanpa zona sebagai UTC, lalu mengubahnya menjadi WIB."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(WIB)


def _waktu_kedatangan_score(waktu_masuk: datetime | None) -> float:
    """Skala C2: jam operasional=1, transisi=3, dan di luar jam=5."""
    if waktu_masuk is None:
        return 1.0
    waktu = _as_wib(waktu_masuk).time().replace(
        second=0, microsecond=0, tzinfo=None
    )
    if time(8, 0) <= waktu <= time(16, 0):
        return 1.0
    if time(6, 0) <= waktu < time(8, 0) or time(16, 0) < waktu <= time(18, 0):
        return 3.0
    return 5.0


def _frekuensi_score(frekuensi: int) -> float:
    """Skala C3 berdasarkan jumlah kunjungan pada bulan yang sedang dianalisis."""
    if frekuensi <= 3:
        return 1.0
    if frekuensi <= 8:
        return 3.0
    return 5.0


def _durasi_score(waktu_masuk: datetime | None, waktu_keluar: datetime | None) -> float:
    """Skala C4; kunjungan yang belum checkout dianggap berdurasi lebih dari 6 jam."""
    if waktu_masuk is None or waktu_keluar is None:
        return 5.0
    durasi_jam = (_as_wib(waktu_keluar) - _as_wib(waktu_masuk)).total_seconds() / 3600
    if durasi_jam < 3:
        return 1.0
    if durasi_jam <= 6:
        return 3.0
    return 5.0


def _lokasi_score(jumlah_lokasi: int, jenis: Any) -> float:
    """Skala C5, dengan pengecualian Lainnya agar tidak dihukum tanpa tujuan lokasi."""
    if _is_lainnya(jenis):
        return 1.0
    if jumlah_lokasi <= 1:
        return 1.0
    if jumlah_lokasi == 2:
        return 3.0
    return 5.0


def _keterangan_dominan(kontribusi: dict[str, float], kriteria: dict[str, float]) -> str:
    """Menghasilkan alasan singkat dari kriteria dengan kontribusi terbobot tertinggi."""
    labels = {
        "C1": "Jenis tamu perlu ditinjau",
        "C2": (
            "Kedatangan di luar jam operasional"
            if kriteria["C2"] >= 4
            else "Kedatangan pada jam transisi"
        ),
        "C3": (
            "Frekuensi kunjungan sangat tinggi"
            if kriteria["C3"] >= 5
            else "Frekuensi kunjungan cukup tinggi"
        ),
        "C4": (
            "Durasi kunjungan terlalu lama"
            if kriteria["C4"] >= 5
            else "Durasi kunjungan cukup lama"
        ),
        "C5": (
            "Mengunjungi banyak lokasi pos"
            if kriteria["C5"] >= 5
            else "Mengunjungi beberapa lokasi pos"
        ),
    }
    nilai_tertinggi = max(kontribusi.values())
    dominan = [
        key
        for key, nilai in kontribusi.items()
        if abs(nilai - nilai_tertinggi) <= 1e-12
    ]
    return "; ".join(labels[key] for key in dominan)


def calculate_aras(visits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Agregasikan kunjungan per identitas dan hitung nilai ARAS dalam satu bulan.

    Setiap entri `visits` memiliki `id_pengunjung`, `nama`, `nomor_telepon`,
    `kode_qr`, `tipe_kunjungan`, `check_in_time`, `check_out_time`, serta
    `jumlah_lokasi`. Perhitungan bersifat murni agar bisa dipakai kembali oleh
    API web maupun integrasi aplikasi mobile.
    """
    if not visits:
        return []

    # 1. Ubah data kunjungan menjadi skor mentah dan agregasikan tiap identitas.
    kelompok: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for visit in visits:
        kelompok[visit["id_pengunjung"]].append(visit)

    alternatif: list[dict[str, Any]] = []
    for identitas, riwayat in kelompok.items():
        jumlah = len(riwayat)
        skor_c1 = [_jenis_tamu_score(item.get("tipe_kunjungan")) for item in riwayat]
        skor_c2 = [
            _waktu_kedatangan_score(item.get("check_in_time"))
            for item in riwayat
        ]
        skor_c4 = [
            _durasi_score(item.get("check_in_time"), item.get("check_out_time"))
            for item in riwayat
        ]
        skor_c5 = [
            _lokasi_score(
                int(item.get("jumlah_lokasi") or 0),
                item.get("tipe_kunjungan"),
            )
            for item in riwayat
        ]

        # C1/C2/C4/C5 dirata-ratakan karena satu orang dapat memiliki pola
        # berbeda pada setiap kunjungan; C3 dihitung sebagai frekuensi bulanan.
        kriteria = {
            "C1": sum(skor_c1) / jumlah,
            "C2": sum(skor_c2) / jumlah,
            "C3": _frekuensi_score(jumlah),
            "C4": sum(skor_c4) / jumlah,
            "C5": sum(skor_c5) / jumlah,
        }
        terakhir = max(
            riwayat,
            key=lambda item: _as_wib(item["check_in_time"])
            if item.get("check_in_time")
            else datetime.min.replace(tzinfo=WIB),
        )
        alternatif.append(
            {
                "identitas_pengunjung": identitas,
                "kode_qr": terakhir.get("kode_qr") or "",
                "nama": terakhir.get("nama") or "",
                "nomor_telepon": terakhir.get("nomor_telepon") or str(identitas),
                "frekuensi": jumlah,
                "kriteria": kriteria,
                "detail_kunjungan": [item.get("detail", {}) for item in riwayat],
            }
        )

    # 2. Matriks keputusan X diawali dengan alternatif optimal A0.
    # 3. Normalisasi kolom dilakukan dengan membagi setiap nilai total kolom,
    #    termasuk A0. Karena seluruh kriteria adalah benefit, tidak ada inversi.
    total_kolom = {
        key: ALTERNATIF_OPTIMAL[key]
        + sum(item["kriteria"][key] for item in alternatif)
        for key in BOBOT_KRITERIA
    }

    # 4. Matriks ternormalisasi terbobot D = X_norm * W.
    kontribusi_optimal = {
        key: (ALTERNATIF_OPTIMAL[key] / total_kolom[key]) * BOBOT_KRITERIA[key]
        for key in BOBOT_KRITERIA
    }

    # 5. Fungsi optimalitas A0 dan Si adalah jumlah kontribusi terbobot.
    # 6. Tingkat utilitas Ki = Si / S0, lalu dibulatkan empat desimal.
    nilai_optimal = sum(kontribusi_optimal.values())
    for item in alternatif:
        kontribusi = {
            key: (item["kriteria"][key] / total_kolom[key]) * BOBOT_KRITERIA[key]
            for key in BOBOT_KRITERIA
        }
        nilai_fungsi = sum(kontribusi.values())
        ki = round(nilai_fungsi / nilai_optimal, 4)
        status = "Anomali" if ki >= AMBANG_ANOMALI else "Normal"
        item.update(
            {
                "skor_anomali": ki,
                "status": status,
                "keterangan": (
                    _keterangan_dominan(kontribusi, item["kriteria"])
                    if status == "Anomali"
                    else "-"
                ),
                "status_teguran": "Belum ditegur",
                "catatan_teguran": "",
                "ditindak_oleh": "",
            }
        )

    # Status anomali lebih dahulu, kemudian Ki tertinggi ke terendah.
    alternatif.sort(
        key=lambda item: (item["status"] != "Anomali", -item["skor_anomali"], item["nama"])
    )
    return alternatif
