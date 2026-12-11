# Panduan Proyek — Visitor Management System

Dokumen ini menjadi peta belajar untuk memahami struktur kode dan alur kerja aplikasi. Mulailah dari bagian **Gambaran arsitektur**, lalu ikuti satu alur fitur dari UI sampai database sebelum membaca modul lain.

## 1. Gambaran aplikasi

Aplikasi ini mengelola registrasi pengunjung, barcode kunjungan, pemeriksaan di pos keamanan dan lokasi tujuan, serta administrasi dan deteksi anomali bulanan.

Teknologi utama:

- **FastAPI** untuk halaman web dan REST API.
- **SQLAlchemy async** untuk akses database.
- **Alembic** untuk perubahan skema database.
- **Pydantic** untuk validasi bentuk data masuk/keluar.
- **Jinja2**, HTML, CSS, dan JavaScript untuk halaman web.
- **ARAS** untuk menghitung skor risiko/anomali pengunjung berdasarkan riwayat bulanan.

Gambaran arsitektur:

```text
Browser / aplikasi mobile
  ├─ Halaman HTML + static/assets/js/main.js
  └─ HTTP request
       ↓
app/main.py → app/api/v1/api.py → app/api/v1/endpoints/
                                      ↓
                       schemas / dependencies / services
                                      ↓
                           repositories / SQLAlchemy
                                      ↓
                              database
```

Tidak semua endpoint mengikuti pemisahan lapisan yang sama. Contohnya, sebagian endpoint admin dan scan menjalankan query SQLAlchemy langsung di file endpoint, sedangkan registrasi kunjungan menggunakan service dan repository.

## 2. Mulai menjalankan proyek (Windows / PowerShell)

### Prasyarat

- Python yang kompatibel dengan paket pada [requirements.txt](requirements.txt).
- Database PostgreSQL yang dapat diakses aplikasi.
- Git (opsional untuk mengambil/mengelola kode).

### Instalasi

Jalankan perintah dari folder proyek:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Jika PowerShell memblokir aktivasi virtual environment, gunakan interpreter di `.venv\Scripts\python.exe` secara langsung, atau ikuti kebijakan aktivasi Python yang berlaku di komputer Anda.

### Konfigurasi

Buat file `.env` di root proyek. Jangan masukkan kredensial asli ke Git. Bentuk variabel yang dibaca aplikasi:

```dotenv
PROJECT_NAME=Visitor Management System
API_V1_STR=/api/v1
SECRET_KEY=ganti-dengan-secret-random-yang-panjang
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=1440
DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@HOST:5432/NAMA_DATABASE
REDIS_URL=redis://localhost:6379/0
MAIN_POS_ID=2
```

`SECRET_KEY` dan `DATABASE_URL` wajib disediakan karena [app/core/config.py](app/core/config.py) memuat pengaturan saat aplikasi diimpor. `MAIN_POS_ID` mengidentifikasi pos gerbang utama; nilainya harus cocok dengan data pos di database. `REDIS_URL` dikonfigurasi, tetapi tidak dipakai pada alur utama yang dijelaskan di panduan ini.

### Siapkan database dan jalankan

```powershell
alembic upgrade head
python -m uvicorn app.main:app --reload
```

Alamat pengembangan default: `http://127.0.0.1:8000`.

- Form registrasi: `http://127.0.0.1:8000/static/register.html`
- Halaman login: `http://127.0.0.1:8000/login`
- Dokumentasi API: `http://127.0.0.1:8000/docs`
- OpenAPI JSON: `http://127.0.0.1:8000/api/v1/openapi.json`

Halaman registrasi berada di folder static, bukan route `/` tersendiri. Untuk masuk ke halaman admin, akun harus tersedia di tabel `pengguna`.

### Data contoh

`python seed.py` menghapus data lama pada tabel tujuan kunjungan, kunjungan, pengunjung, kendaraan, pos, dan mitra perusahaan sebelum memasukkan data contoh. Jalankan hanya pada database pengembangan yang boleh dikosongkan. Script tersebut tidak membuat akun admin.

## 3. Peta folder dan file

| Lokasi | Tanggung jawab |
|---|---|
| [app/main.py](app/main.py) | Membuat aplikasi FastAPI, memasang CORS/static/template, halaman web, dan API router. |
| [app/api/v1/api.py](app/api/v1/api.py) | Menggabungkan router endpoint dan menetapkan prefix/tag API. |
| [app/api/v1/endpoints/](app/api/v1/endpoints) | HTTP routes: validasi request, autentikasi/otorisasi, pemanggilan logika, dan response. |
| [app/core/config.py](app/core/config.py) | Konfigurasi dari environment dan `.env`. |
| [app/core/database.py](app/core/database.py) | Engine async, session factory, deklarasi `Base`, dan dependency `get_db`. |
| [app/core/dependencies.py](app/core/dependencies.py) | Mengambil user dari JWT header/cookie dan memeriksa hak admin. |
| [app/core/security.py](app/core/security.py) | Hash/verifikasi password dan pembuatan JWT. |
| [app/schemas/](app/schemas) | Kontrak dan validasi payload API menggunakan Pydantic. |
| [app/models/](app/models) | Pemetaan tabel dan relasi SQLAlchemy. |
| [app/repositories/](app/repositories) | Query data yang digunakan bersama oleh service/endpoint. |
| [app/services/](app/services) | Aturan proses aplikasi, seperti registrasi kunjungan dan deteksi anomali. |
| [app/services/aras/aras_calculator.py](app/services/aras/aras_calculator.py) | Perhitungan ARAS murni dari daftar kunjungan. |
| [templates/](templates) | Halaman Jinja2 untuk login dan panel admin. |
| [static/](static) | Form pendaftaran, halaman barcode, CSS, JavaScript, dan gambar. |
| [alembic/versions/](alembic/versions) | Riwayat migrasi skema database. |
| [seed.py](seed.py) | Mengosongkan sebagian tabel dan mengisi data pengembangan. |
| [tests/](tests) | Pengujian unit/service, ARAS, workflow anomali, dan migrasi identitas. |

### Pola membaca file

Untuk memahami satu fitur, telusuri urutan ini:

1. UI mengirim request dari `static/` atau `templates/`.
2. Router API menetapkan URL dan dependency.
3. Schema menjelaskan bentuk data request/response.
4. Service mengatur aturan proses fitur (jika fitur menggunakan service).
5. Repository/model menjelaskan query dan struktur penyimpanan.
6. Test menunjukkan contoh perilaku yang dianggap benar.

## 4. Model data inti

Relasi konseptualnya:

```text
pengunjung 1 ─── * kunjungan * ─── 0..1 kendaraan
                         │
                         ├── * tujuan_kunjungan ─── 1 pos
                         ├── * log_aktivitas ────── pengguna / pos
                         └── 0..1 mitra_perusahaan

pengunjung 1 ─── * anomaly_actions (satu tindak lanjut per pengunjung/bulan)
```

- **`pengunjung`**: identitas orang (nama, telepon, alamat). Pengunjung yang mendaftar lagi dengan nomor telepon yang sama digunakan kembali oleh service registrasi.
- **`kunjungan`**: satu transaksi kedatangan, barcode, tipe, status, waktu daftar/check-in/check-out, kendaraan, dan catatan.
- **`tujuan_kunjungan`**: lokasi yang harus didatangi beserta orang yang ditemui, keperluan, status dan waktu masuk/keluar lokasi.
- **`kendaraan`**, **`pos`**, **`mitra_perusahaan`**: data master terkait kunjungan.
- **`pengguna`**: akun admin/security; security dapat ditautkan ke satu pos lewat `id_pos`.
- **`log_aktivitas`**: jejak aksi, pelaku, pos, hasil, keterangan, serta waktu.
- **`hasil_anomali`**: tabel hasil analisis historis yang ada pada model; kalkulasi ARAS saat ini dilakukan langsung saat diminta.
- **`anomaly_actions`**: tindak lanjut per identitas dan periode bulan, termasuk catatan security dan status persetujuan admin.

Definisi model ada di [app/models/visitor.py](app/models/visitor.py), [app/models/visit.py](app/models/visit.py), [app/models/user.py](app/models/user.py), [app/models/log.py](app/models/log.py), [app/models/anomaly.py](app/models/anomaly.py), dan [app/models/anomaly_action.py](app/models/anomaly_action.py).

## 5. Alur bisnis end-to-end

### A. Registrasi dan pembuatan barcode

1. Pengunjung membuka `/static/register.html`. JavaScript di [static/assets/js/main.js](static/assets/js/main.js) memuat daftar mitra/POS dan menangani combobox, validasi form, serta penambahan beberapa tujuan.
2. Untuk tipe selain **Lainnya**, browser mengirim `POST /api/v1/api/Registrasi/submit`. Untuk **Lainnya**, browser mengirim `POST /api/v1/api/kunjungan/lainnya`.
3. [app/api/v1/endpoints/visits.py](app/api/v1/endpoints/visits.py) menerima schema dari [app/schemas/visit_schema.py](app/schemas/visit_schema.py), lalu memanggil `VisitService.register_visit()`.
4. [app/services/visit_service.py](app/services/visit_service.py) mencari/membuat identitas pengunjung, mencari/membuat kendaraan jika ada nomor polisi, membuat ID kunjungan dan barcode, menyimpan kunjungan berstatus `DRAFT`, lalu menyimpan daftar tujuan.
5. [app/repositories/visit_repo.py](app/repositories/visit_repo.py) menangani query/create untuk pengunjung, kendaraan, kunjungan, dan tujuan. Service melakukan `flush()` agar ID tersedia, kemudian `commit()`.
6. Response mengembalikan barcode. Browser meneruskan pengguna ke `/static/barcode.html` dan menampilkan barcode beserta data ringkas.

Barcode dianggap kedaluwarsa setelah 24 jam sejak `created_at`; pemeriksaan ini ada di alur scan. Halaman barcode sendiri hanya menampilkan data yang dikirim lewat URL.

### B. Scan mobile/security

API mobile berada di prefix `/api/v1/mobile`. Autentikasi memakai JWT dari header `Authorization: Bearer ...`; akun security/admin juga wajib memiliki `id_pos`.

1. Aplikasi mobile mengambil posisi dan daftar kunjungan melalui `GET /pos` dan `GET /visitors`.
2. `POST /scans` memeriksa barcode, masa berlaku, status, dan kecocokan pos. Di pos utama alur dapat menampilkan anomali; di pos tujuan alur memproses masuk/keluar dari lokasi.
3. `POST /status` melakukan aksi eksplisit:
   - `checkin_main`: terima kunjungan di gerbang utama jika tidak ada anomali aktif.
   - `checkin_anomaly_main`: izinkan masuk dengan catatan security dan menunggu review admin.
   - `tolak_main`: tolak pengunjung di gerbang.
   - `checkin_dest` / `complete_dest`: masuk/keluar dari tujuan yang ditugaskan.
   - `checkout_main`: checkout setelah tujuan selesai.
   - `complete_main`: selesaikan manual dengan alasan.
4. Setiap aksi mobile dicatat di `log_aktivitas`; endpoint memvalidasi urutan status serta penugasan POS.

Ada juga alur scan API web di `/api/v1/scan` (`preview`, `confirm`, `location/in`, `location/out`, `gate/out`). Ini alur terpisah dari API mobile; sebelum menambah/mengubah scan, periksa kedua modul agar aturan status tidak berbeda.

### C. Status kunjungan

Alur umum status:

```text
DRAFT
  ├─ ditolak → DITOLAK
  └─ diterima gerbang → DALAM_KUNJUNGAN
       ├─ masuk pos tujuan → DALAM_LOKASI
       │    └─ keluar pos tujuan → DALAM_KUNJUNGAN
       └─ checkout/selesai manual → SELESAI
```

Status tujuan per lokasi: `MENUNGGU` → `DIDALAM` → `SELESAI`. API mobile meminta tujuan diproses satu per satu. Untuk kunjungan kedaluwarsa yang masih aktif, admin dapat menandai `HILANG` atau `SELESAI` dengan catatan; aksi ini juga membuat log.

### D. Panel admin dan data pengunjung

`app/main.py` menyajikan halaman admin Jinja2, dengan `get_current_admin` sebagai dependency pada route halaman. Template utamanya meliputi dashboard, pengunjung, anomali, log, POS, mitra, dan pengguna. [templates/admin_base.html](templates/admin_base.html) adalah layout dasar; [static/assets/js/main.js](static/assets/js/main.js) hanya menangani form registrasi, sedangkan perilaku panel admin berada di template masing-masing.

API admin berada di `/api/v1/admin`. Fitur utamanya:

- Statistik dan live monitoring dashboard.
- Daftar pengunjung dengan pencarian, filter periode, dan pagination.
- Ekspor CSV/XLSX, template impor, dan impor pengunjung.
- Penyelesaian status kunjungan kedaluwarsa.
- Hasil analisis anomali, ekspor ARAS, dan tindak lanjut admin.
- Ringkasan data mobile dan log aktivitas.

Untuk belajar satu halaman admin, buka template-nya lalu cari pemanggilan `fetch()` di template tersebut; cocokkan URL dengan router admin dan telusuri sampai query/model.

### E. Deteksi anomali bulanan dengan ARAS

1. [app/services/anomaly_service.py](app/services/anomaly_service.py) menentukan rentang bulan WIB, mengambil kunjungan yang memiliki waktu check-in, dan mengubahnya menjadi input terstruktur.
2. [app/services/aras/aras_calculator.py](app/services/aras/aras_calculator.py) mengelompokkan data berdasarkan identitas pengunjung dan memberi skor lima kriteria:
   - C1 jenis tamu.
   - C2 waktu kedatangan.
   - C3 frekuensi kunjungan bulanan.
   - C4 durasi kunjungan.
   - C5 jumlah lokasi tujuan.
3. Nilai dinormalisasi dengan alternatif optimal, dikalikan bobot, lalu menghasilkan skor utilitas `Ki`. Nilai `Ki >= 0.50` diberi status `Anomali`.
4. `GET /api/v1/admin/anomalies?month=YYYY-MM` menyatukan hasil hitung dan tindak lanjut yang menunggu persetujuan.
5. Security di pos utama dapat mengizinkan pengunjung berstatus anomali dengan catatan. Status review menjadi **Menunggu persetujuan**.
6. Admin menyimpan tindak lanjut lewat `/api/v1/admin/anomalies/{visitor_id}/action`; setelah disetujui status anomali bulan itu tidak lagi ditampilkan sebagai anomali aktif.

Pengujian ARAS yang baik dimulai dari [tests/test_aras_calculator.py](tests/test_aras_calculator.py), kemudian alur security/admin di [tests/test_anomaly_workflow.py](tests/test_anomaly_workflow.py).

## 6. Peta endpoint

Semua endpoint API berada di bawah prefix `/api/v1`.

| Router | Prefix | Fungsi utama |
|---|---|---|
| `auth` | `/auth` | Login, profil saat ini, dan CRUD pengguna (pengguna dikelola admin). |
| `visits` | `/api` | Registrasi kunjungan reguler dan tipe Lainnya. |
| `scan` | `/scan` | Preview barcode, konfirmasi gerbang, scan masuk/keluar tujuan, checkout gerbang. |
| `pos` | `/api/pos` | Daftar POS dan POS tujuan, CRUD POS. |
| `mitra` | `/api/mitra` | Daftar dan CRUD mitra perusahaan. |
| `admin` | `/admin` | Dashboard, pengunjung, impor/ekspor, anomali, dan log. |
| `mobile` | `/mobile` | Data POS/pengunjung, scan barcode, status kunjungan, dan anomali untuk security. |
| `anomaly` | `/anomaly` | Router saat ini masih stub/kosong; jangan menganggap ini sebagai implementasi deteksi anomali. |

Contoh URL lengkap:

- `POST /api/v1/auth/login`
- `POST /api/v1/api/Registrasi/submit`
- `GET /api/v1/scan/preview/{kode_qr}`
- `GET /api/v1/admin/visitors`
- `POST /api/v1/mobile/status`

Perhatikan `/api` pada prefix registrasi dan POS: karena router API sudah punya prefix `/api/v1`, beberapa URL akhirnya memang memiliki segmen `/api` tambahan.

## 7. Login, token, dan akses

- `POST /api/v1/auth/login` menerima form OAuth2 (`username` berisi username atau email, plus password) dan mengembalikan access token JWT.
- Password diverifikasi terhadap hash bcrypt; token berisi `sub` dan role serta masa berlaku.
- `get_current_user` menerima token dari header Bearer atau cookie `access_token`.
- `get_current_admin` menolak pengguna yang bukan admin.
- API mobile memakai `get_current_user`, lalu memeriksa role security/admin dan assignment `id_pos`.
- CRUD pengguna admin berada di `auth.py`; akun security harus memiliki POS.

Jangan menyimpan password plain text atau menaruh secret produksi di source control. Untuk mengecek proteksi endpoint tertentu, periksa dependency yang dipasang langsung pada route—tidak semua router menerapkan dependency admin secara menyeluruh.

## 8. Database dan migrasi

- Model SQLAlchemy mewakili tabel; `app/models/__init__.py` mengimpor model agar metadata Alembic lengkap.
- [alembic/env.py](alembic/env.py) mengambil `DATABASE_URL` dari konfigurasi aplikasi dan menghubungkan metadata ke migrasi.
- Setiap file di `alembic/versions/` memiliki `upgrade()` dan `downgrade()`.
- `alembic upgrade head` menerapkan semua migrasi sampai revisi terbaru.
- Untuk meninjau urutan perubahan, ikuti `down_revision` dari migrasi terbaru ke awal. Migrasi identitas terakhir menggabungkan pengunjung dengan nomor telepon sama dan menambahkan unique index nomor telepon non-kosong.

Perubahan tabel sebaiknya dilakukan lewat migrasi Alembic, bukan hanya mengubah model. Setelah mengubah model, tinjau hasil `alembic revision --autogenerate -m "deskripsi"` sebelum menerapkan migrasi.

## 9. Pengujian

Jalankan seluruh test dengan interpreter environment proyek:

```powershell
python -m unittest discover -s tests -v
```

Kelompok test yang tersedia:

- `test_visit_service.py`: perilaku service registrasi dan penggunaan ulang identitas pengunjung.
- `test_aras_calculator.py`: agregasi, kriteria, dan hasil skor ARAS.
- `test_anomaly_workflow.py`: rentang waktu bulanan, alur approval, dan keputusan security/admin.
- `test_visitor_identity_migration.py`: migrasi penggabungan data pengunjung berdasarkan telepon.

Saat mengubah satu fitur, jalankan test terkait terlebih dahulu, lalu seluruh suite jika memungkinkan.

## 10. Urutan belajar yang disarankan

1. Baca [app/main.py](app/main.py), [app/api/v1/api.py](app/api/v1/api.py), dan [app/core/config.py](app/core/config.py) untuk memahami bootstrap.
2. Ikuti registrasi dari [static/register.html](static/register.html) → [static/assets/js/main.js](static/assets/js/main.js) → [app/api/v1/endpoints/visits.py](app/api/v1/endpoints/visits.py) → schema → service → repository → model.
3. Baca model kunjungan dan statusnya, lalu telusuri endpoint scan web dan mobile.
4. Pahami autentikasi dari [app/api/v1/endpoints/auth.py](app/api/v1/endpoints/auth.py) → [app/core/security.py](app/core/security.py) → [app/core/dependencies.py](app/core/dependencies.py).
5. Pelajari satu halaman admin, lalu ikuti fetch/API/query dan hubungkan dengan template.
6. Pelajari analisis anomali dari service bulanan → kalkulator ARAS → API admin/mobile → `AnomalyAction`.
7. Terakhir, baca migrasi Alembic dan test untuk memahami evolusi skema dan aturan yang dijaga.

## 11. Hal yang perlu diperhatikan saat membaca kode

- Operasi waktu menggunakan WIB (UTC+7) pada sejumlah alur. Database dapat mengembalikan waktu tanpa timezone; periksa konversi di fungsi terkait sebelum membandingkan waktu.
- `VisitService.register_visit()` menggabungkan identitas pengunjung berdasarkan nomor telepon jika tersedia. Kebijakan perubahan nomor telepon berdampak pada migrasi identitas dan histori anomali.
- Implementasi registrasi **Lainnya** menggunakan schema/payload khusus dan tidak menyimpan daftar tujuan dari browser.
- Endpoint scan web dan mobile memiliki implementasi aturan status masing-masing. Perubahan lifecycle harus diuji di keduanya.
- Saat ini terdapat deklarasi route yang berulang di beberapa modul, dan router scan didaftarkan lebih dari sekali di [app/api/v1/api.py](app/api/v1/api.py). Periksa route yang terdaftar dan OpenAPI sebelum mengandalkan perilaku nama/fungsi tertentu.
- `app/api/v1/endpoints/anomaly.py` masih kosong; kalkulasi yang berjalan sekarang ada di `services/anomaly_service.py` dan endpoint admin/mobile.
- `seed.py` destruktif untuk sebagian data, jadi jangan jalankan terhadap database berisi data yang ingin dipertahankan.