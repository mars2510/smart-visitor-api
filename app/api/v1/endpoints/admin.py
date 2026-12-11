import csv
import math
import re
import secrets
import uuid
import zipfile
from datetime import date, datetime, timezone, timedelta
from io import BytesIO, StringIO
from numbers import Real
import random

import pandas as pd
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel
from starlette.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func, desc, or_
from app.core.database import get_db
from app.models.visit import Visit, VisitDestination
from app.models.log import ActivityLog
from app.models.anomaly import AnomalyResult
from app.models.anomaly_action import AnomalyAction
from app.models.visitor import Visitor, Pos, Vehicle
from sqlalchemy.orm import selectinload
from app.core.dependencies import get_current_admin
from app.models.user import User
from app.services.anomaly_service import calculate_monthly_anomalies

router = APIRouter()

_VISITOR_EXPORT_HEADERS = (
    "Nama",
    "Telepon",
    "Alamat / PT",
    "Barcode",
    "Tipe Kunjungan",
    "Status",
    "Kendaraan",
    "Waktu Daftar (WIB)",
    "Waktu Masuk (Telah Divalidasi)",
    "Waktu Keluar Area Komplek",
    "Jumlah Lokasi Pos Tujuan",
)
_VISIT_TYPE_NAMES = {
    "tamu umum": "Tamu Umum",
    "supplier": "Supplier",
    "vendor": "Vendor",
    "kedinasan": "Kedinasan",
    "lainnya": "Lainnya",
}
_IMPORT_TIMEZONE = timezone(timedelta(hours=7))


class ExpiredVisitResolution(BaseModel):
    status: str
    catatan: str


class AnomalyActionRequest(BaseModel):
    catatan: str


def _import_text(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if re.fullmatch(r"\d+\.0", text):
        return text[:-2]
    return "" if text == "-" else text


def _visitor_import_key(nama: str, telepon: str | None) -> tuple[str, str]:
    phone = _import_text(telepon)
    if phone:
        return "telepon", phone
    return "nama", nama.strip()


def _parse_import_datetime(value, required: bool = False) -> datetime | None:
    text = _import_text(value)
    if not text:
        if required:
            raise ValueError("Waktu Masuk (Telah Divalidasi) wajib diisi.")
        return None

    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, datetime.min.time())
    elif isinstance(value, Real) and not isinstance(value, bool):
        try:
            parsed = datetime(1899, 12, 30) + timedelta(days=float(value))
        except (OverflowError, ValueError) as error:
            raise ValueError(f"Format tanggal tidak valid: {text}") from error
    else:
        iso_date = re.match(r"^\d{4}-\d{1,2}-\d{1,2}(?:$|[ T])", text)
        converted = pd.to_datetime(
            text,
            errors="coerce",
            dayfirst=not bool(iso_date),
        )
        if pd.isna(converted):
            raise ValueError(f"Format tanggal tidak valid: {text}")
        parsed = converted.to_pydatetime()

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_IMPORT_TIMEZONE)
    return parsed.astimezone(timezone.utc)


def _parse_import_vehicle(value) -> tuple[str | None, str | None]:
    text = _import_text(value)
    if not text:
        return None, None

    parenthesized = re.fullmatch(r"(.*?)\s*\((.*?)\)\s*", text)
    if parenthesized:
        vehicle_type, plate = parenthesized.groups()
    elif " - " in text:
        vehicle_type, plate = text.rsplit(" - ", 1)
    else:
        vehicle_type, plate = text, ""

    vehicle_type = vehicle_type.strip() or None
    plate = plate.strip() or None
    return vehicle_type, plate


# def _new_import_qr() -> str:
#     token = "".join(
#         secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4)
#     )
#     return f"ADR-{datetime.now(timezone.utc):%Y%m%d}-{token}"

def _new_import_qr() -> str:
        characters = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789" 
        random_str = ''.join(random.choices(characters, k=6))
        return f"ADR-{random_str}"


def _chunks(values: list, size: int = 500):
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _is_expired(created_at: datetime) -> bool:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at < datetime.now(timezone.utc) - timedelta(hours=24)


def _visitor_date_bounds(
    period: str,
    date_filter: str | None,
    month_filter: str | None,
) -> tuple[datetime, datetime] | None:
    wib = timezone(timedelta(hours=7))
    today = datetime.now(wib).date()
    try:
        if period == "day":
            selected = date.fromisoformat(date_filter) if date_filter else today
            start_local = datetime.combine(selected, datetime.min.time(), tzinfo=wib)
            end_local = start_local + timedelta(days=1)
        elif period == "month":
            month = month_filter or today.strftime("%Y-%m")
            start_date = date.fromisoformat(f"{month}-01")
            next_month = (
                date(start_date.year + 1, 1, 1)
                if start_date.month == 12
                else date(start_date.year, start_date.month + 1, 1)
            )
            start_local = datetime.combine(start_date, datetime.min.time(), tzinfo=wib)
            end_local = datetime.combine(next_month, datetime.min.time(), tzinfo=wib)
        elif period == "all":
            return None
        else:
            raise HTTPException(status_code=400, detail="Filter periode tidak valid.")
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail="Format tanggal/periode tidak valid.",
        ) from error
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _apply_visitor_filters(stmt, search: str | None, bounds):
    if search:
        search_filter = f"%{search}%"
        stmt = stmt.where(
            (Visitor.nama.ilike(search_filter))
            | (Visitor.telepon.ilike(search_filter))
            | (Visit.kode_qr.ilike(search_filter))
            | (Visitor.alamat.ilike(search_filter))
        )
    if bounds:
        start, end = bounds
        stmt = stmt.where(Visit.created_at >= start, Visit.created_at < end)
    return stmt


def _visitor_query(search: str | None, bounds):
    stmt = (
        select(Visit, Visitor, Vehicle)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        .outerjoin(Vehicle, Visit.id_kendaraan == Vehicle.id_kendaraan)
        .options(selectinload(Visit.tujuan))
    )
    return _apply_visitor_filters(stmt, search, bounds)


def _visitor_export_values(visit: Visit, visitor: Visitor, vehicle: Vehicle | None):
    return [
        visitor.nama or "",
        visitor.telepon or "",
        visitor.alamat or "",
        visit.kode_qr or "",
        visit.tipe_kunjungan or "",
        visit.status or "",
        f"{vehicle.jenis_kendaraan or ''} ({vehicle.nomor_polisi or ''})"
        if vehicle
        else "",
        to_wib(visit.created_at),
        to_wib(visit.check_in_time),
        to_wib(visit.check_out_time),
        len(visit.tujuan or []),
    ]


# ==========================================
# FUNGSI BANTUAN (HELPER)
# ==========================================
def to_wib(dt: datetime, format_str: str = "%Y-%m-%d %H:%M"):
    """Mengubah waktu UTC (database) ke Waktu Indonesia Barat (WIB / UTC+7)"""
    if not dt:
        return "-"
    # Pastikan datetime memiliki timezone (aware)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    # Konversi ke WIB
    wib_time = dt.astimezone(timezone(timedelta(hours=7)))
    return wib_time.strftime(format_str)


# ==========================================
# 1. ENDPOINT DASHBOARD STATISTIK
# ==========================================
@router.get("/dashboard/stats")
async def get_dashboard_stats(db: AsyncSession = Depends(get_db)):
    wib = timezone(timedelta(hours=7))
    today = datetime.now(wib).date()
    start = datetime.combine(today, datetime.min.time(), tzinfo=wib).astimezone(timezone.utc)
    end = (datetime.combine(today, datetime.min.time(), tzinfo=wib) + timedelta(days=1)).astimezone(timezone.utc)

    stmt_total = select(func.count(Visit.id_kunjungan)).where(
        Visit.check_in_time >= start,
        Visit.check_in_time < end,
    )
    total = (await db.execute(stmt_total)).scalar() or 0

    stmt_in_loc = select(func.count(Visit.id_kunjungan)).where(
        Visit.status == "DALAM_LOKASI",
        Visit.check_in_time >= start,
        Visit.check_in_time < end,
    )
    in_loc = (await db.execute(stmt_in_loc)).scalar() or 0

    stmt_in_visit = select(func.count(Visit.id_kunjungan)).where(
        Visit.status == "DALAM_KUNJUNGAN",
        Visit.check_in_time >= start,
        Visit.check_in_time < end,
    )
    in_visit = (await db.execute(stmt_in_visit)).scalar() or 0

    completed_today = (
        await db.execute(
            select(func.count(Visit.id_kunjungan)).where(
                Visit.status == "SELESAI",
                Visit.check_out_time >= start,
                Visit.check_out_time < end,
            )
        )
    ).scalar() or 0
    rejected_today = (
        await db.execute(
            select(func.count(Visit.id_kunjungan)).where(
                Visit.status == "DITOLAK",
                Visit.check_in_time >= start,
                Visit.check_in_time < end,
            )
        )
    ).scalar() or 0

    current_month = datetime.now().strftime("%Y-%m")
    stmt_anom = select(func.count(AnomalyResult.id)).where(
        AnomalyResult.is_anomaly == True,
        AnomalyResult.analysis_month == current_month
    )
    anom = (await db.execute(stmt_anom)).scalar() or 0

    return {
        "total_today": total,
        "in_location": in_loc,
        "in_visit": in_visit,
        "completed_today": completed_today,
        "rejected_today": rejected_today,
        "anomaly_month": anom
    }


# ==========================================
# 2. ENDPOINT LIVE MONITORING
# ==========================================
@router.get("/dashboard/live-monitoring")
async def get_live_monitoring(db: AsyncSession = Depends(get_db)):
    # Ambil kunjungan yang statusnya DRAFT, DALAM_KUNJUNGAN, atau DALAM_LOKASI
    stmt = (
        select(Visit, Visitor, Pos)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        # Gunakan outerjoin agar data DRAFT yang belum punya tujuan tetap muncul
        .outerjoin(VisitDestination, Visit.id_kunjungan == VisitDestination.id_kunjungan)
        .outerjoin(Pos, VisitDestination.id_pos == Pos.id_pos)
        .where(Visit.status.in_(["DRAFT", "DALAM_KUNJUNGAN", "DALAM_LOKASI"]))
        .order_by(desc(Visit.created_at))
        .limit(50)
    )
    
    result = await db.execute(stmt)
    rows = result.all()

    data = []
    for visit, visitor, pos in rows:
        # Ambil nama POS, jika tidak ada tampilkan strip
        nama_pos = pos.nama_pos if pos else "-"
        
        # Format Waktu Masuk (Gunakan check_in_time, jika kosong "-")
        waktu_masuk = to_wib(visit.check_in_time, "%H:%M") if visit.check_in_time else "-"

        is_expired = _is_expired(visit.created_at)
        data.append({
            "kode": visit.kode_qr,
            "nama": visitor.nama,
            "tujuan": nama_pos,
            "waktu": waktu_masuk,
            "status": visit.status
        })
    return data
async def get_live_monitoring(db: AsyncSession = Depends(get_db)):
    # Ambil kunjungan yang statusnya belum SELESAI
    stmt = (
        select(Visit, Visitor, Pos)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        .outerjoin(VisitDestination, Visit.id_kunjungan == VisitDestination.id_kunjungan)
        .outerjoin(Pos, VisitDestination.id_pos == Pos.id_pos)
        .where(Visit.status.in_(["DRAFT", "DALAM_KUNJUNGAN", "DALAM_LOKASI"]))
        .order_by(desc(Visit.created_at))
        .limit(50)
    )
    
    result = await db.execute(stmt)
    rows = result.all()

    data = []
    for visit, visitor, pos in rows:
        # Perbaikan: Ambil nama_pos dengan aman
        nama_pos = "Tujuan Belum Diisi"
        if pos is not None:
            nama_pos = pos.nama_pos
        
        # Perbaikan: Format waktu yang aman
        waktu_masuk = "Belum Masuk"
        if visit.check_in_time:
            waktu_masuk = to_wib(visit.check_in_time, "%H:%M")

        data.append({
            "kode": visit.kode_qr,
            "nama": visitor.nama,
            "tujuan": nama_pos,
            "waktu": waktu_masuk,
            "status": visit.status
        })
    return data
    # Ambil kunjungan yang statusnya belum SELESAI
    stmt = (
        select(Visit, Visitor, Pos)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        .outerjoin(VisitDestination, Visit.id_kunjungan == VisitDestination.id_kunjungan)
        .outerjoin(Pos, VisitDestination.id_pos == Pos.id_pos)
        .where(Visit.status.in_(["DRAFT", "DALAM_KUNJUNGAN", "DALAM_LOKASI"]))
        .order_by(desc(Visit.created_at))
        .limit(50)
    )
    
    result = await db.execute(stmt)
    rows = result.all()

    data = []
    for visit, visitor, pos in rows:
        nama_pos = pos.nama_pos if pos else "Tujuan Belum Diisi"
        
        # Ambil jam masuk gerbang (format HH:MM)
        waktu_masuk = to_wib(visit.check_in_time, "%H:%M") if visit.check_in_time else "Belum Masuk"
        
        data.append({
            "kode": visit.kode_qr,
            "nama": visitor.nama,
            "tujuan": nama_pos,
            "waktu": waktu_masuk,
            "status": visit.status
        })
    return data


# ==========================================
# 3. ENDPOINT DATA PENGUNJUNG (Riwayat & Pagination)
# ==========================================
@router.get("/visitors")
async def get_all_visitors(
    page: int = Query(1, ge=1),
    limit: int = Query(10, ge=1, le=100),
    search: str = Query(None),
    period: str = Query("all", pattern="^(day|month|all)$"),
    date_filter: str | None = Query(None),
    month_filter: str | None = Query(None),
    db: AsyncSession = Depends(get_db)
):
    offset = (page - 1) * limit
    bounds = _visitor_date_bounds(period, date_filter, month_filter)
    stmt = _visitor_query(search, bounds)
    count_stmt = _apply_visitor_filters(
        select(func.count(Visit.id_kunjungan)).join(
            Visitor, Visit.id_pengunjung == Visitor.id_pengunjung
        ),
        search,
        bounds,
    )

    # Eksekusi Count
    total_data = (await db.execute(count_stmt)).scalar()
    total_pages = (total_data + limit - 1) // limit if total_data > 0 else 1

    # Eksekusi Data dengan Pagination & Urutkan dari yang terbaru
    stmt = stmt.order_by(desc(Visit.created_at)).offset(offset).limit(limit)
    result = await db.execute(stmt)
    rows = result.all()

    data = []
    for visit, visitor, vehicle in rows:
        # Data Tujuan (tetap dipertahankan untuk info tambahan)
        tujuan_info = "-"
        if visit.tujuan:
            tujuan_info = visit.tujuan[0].tujuan or "-"

        # Susun data kendaraan
        info_kendaraan = "-"
        if vehicle:
            info_kendaraan = f"{vehicle.jenis_kendaraan} ({vehicle.nomor_polisi})"

        is_expired = _is_expired(visit.created_at)
        data.append({
            "id_kunjungan": visit.id_kunjungan,
            "kode_qr": visit.kode_qr,
            "nama": visitor.nama,
            "telepon": visitor.telepon,
            "alamat": visitor.alamat or "-",          # <-- Tambah Alamat
            "kendaraan": info_kendaraan,              # <-- Tambah Kendaraan
            "tipe_kunjungan": visit.tipe_kunjungan,   # <-- Tipe Kunjungan
            "status": visit.status,
            "waktu_daftar": to_wib(visit.created_at),
            "can_resolve_expired": is_expired and visit.status in {
                "DRAFT",
                "DALAM_KUNJUNGAN",
                "DALAM_LOKASI",
            },
        })

    return {
        "data": data,
        "meta": {
            "page": page,
            "limit": limit,
            "total_data": total_data,
            "total_pages": total_pages
        }
    }


@router.get("/visitors/export")
async def export_visitors(
    format: str = Query("xlsx", pattern="^(xlsx|csv)$"),
    search: str | None = Query(None),
    period: str = Query("day", pattern="^(day|month|all)$"),
    date_filter: str | None = Query(None),
    month_filter: str | None = Query(None),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    bounds = _visitor_date_bounds(period, date_filter, month_filter)
    rows = (await db.execute(_visitor_query(search, bounds).order_by(desc(Visit.created_at)))).all()
    headers = _VISITOR_EXPORT_HEADERS
    values = [_visitor_export_values(visit, visitor, vehicle) for visit, visitor, vehicle in rows]
    values = [
        [
            f"'{value}"
            if isinstance(value, str) and value.startswith(("=", "+", "-", "@"))
            else value
            for value in row
        ]
        for row in values
    ]
    period_label = (
        date_filter
        if period == "day" and date_filter
        else month_filter
        if period == "month" and month_filter
        else period
    )
    filename = f"data-pengunjung-{period_label}"

    if format == "csv":
        output = StringIO()
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(values)
        return Response(
            content="\ufeff" + output.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
        )

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Pengunjung"
    worksheet.append(headers)
    for cell in worksheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1769AA")
        cell.alignment = Alignment(horizontal="center")
    for row in values:
        worksheet.append(row)
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    for column, width in {
        "A": 28,
        "B": 18,
        "C": 34,
        "D": 18,
        "E": 20,
        "F": 20,
        "G": 28,
        "H": 22,
        "I": 30,
        "J": 30,
        "K": 26,
    }.items():
        worksheet.column_dimensions[column].width = width

    output = BytesIO()
    workbook.save(output)
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
    )


@router.get("/visitors/import-template")
async def download_visitor_import_template(
    admin: User = Depends(get_current_admin),
):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Pengunjung"
    worksheet.append(_VISITOR_EXPORT_HEADERS)
    for cell in worksheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1769AA")
        cell.alignment = Alignment(horizontal="center")
    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    for column, width in {
        "A": 28,
        "B": 18,
        "C": 34,
        "D": 18,
        "E": 20,
        "F": 20,
        "G": 28,
        "H": 22,
        "I": 30,
        "J": 30,
        "K": 26,
    }.items():
        worksheet.column_dimensions[column].width = width
    output = BytesIO()
    workbook.save(output)
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="template-import-pengunjung.xlsx"'
        },
    )


@router.post("/visitors/import")
async def import_visitors(
    file: UploadFile = File(...),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    extension = (file.filename or "").rsplit(".", 1)[-1].lower()
    if extension not in {"xlsx", "csv"}:
        raise HTTPException(status_code=400, detail="File harus berformat .xlsx atau .csv.")

    contents = await file.read()
    if not contents:
        raise HTTPException(status_code=400, detail="File yang diunggah kosong.")

    try:
        if extension == "xlsx":
            frame = pd.read_excel(
                BytesIO(contents),
                dtype=object,
                keep_default_na=False,
                engine="openpyxl",
            )
        else:
            try:
                frame = pd.read_csv(
                    BytesIO(contents),
                    dtype=object,
                    keep_default_na=False,
                    encoding="utf-8-sig",
                )
            except UnicodeDecodeError:
                frame = pd.read_csv(
                    BytesIO(contents),
                    dtype=object,
                    keep_default_na=False,
                    encoding="cp1252",
                )
    except (
        InvalidFileException,
        OSError,
        UnicodeDecodeError,
        ValueError,
        zipfile.BadZipFile,
        pd.errors.ParserError,
    ) as error:
        raise HTTPException(status_code=400, detail="Format file tidak dapat dibaca.") from error

    frame.columns = [str(column).strip() for column in frame.columns]
    required_headers = {"Nama", "Waktu Masuk (Telah Divalidasi)"}
    missing_headers = required_headers.difference(frame.columns)
    if missing_headers:
        raise HTTPException(
            status_code=400,
            detail=(
                "Header wajib tidak ditemukan: "
                + ", ".join(sorted(missing_headers))
                + ". Gunakan template import pengunjung."
            ),
        )

    skipped = 0
    errors = []
    records = []
    seen_barcodes = set()

    for row_number, (_, row) in enumerate(frame.iterrows(), start=2):
        values = {header: row.get(header, "") for header in _VISITOR_EXPORT_HEADERS}
        if not any(_import_text(value) for value in values.values()):
            skipped += 1
            errors.append(f"Baris {row_number}: baris kosong dilewati.")
            continue

        try:
            name = _import_text(values["Nama"])
            if not name:
                raise ValueError("Nama wajib diisi.")

            check_in_time = _parse_import_datetime(
                values["Waktu Masuk (Telah Divalidasi)"],
                required=True,
            )
            check_out_time = _parse_import_datetime(
                values["Waktu Keluar Area Komplek"]
            )
            created_at = _parse_import_datetime(values["Waktu Daftar (WIB)"])

            visit_type_input = _import_text(values["Tipe Kunjungan"]) or "Tamu Umum"
            visit_type = _VISIT_TYPE_NAMES.get(visit_type_input.casefold())
            if visit_type is None:
                raise ValueError(
                    "Tipe Kunjungan harus Tamu Umum, Supplier, Vendor, Kedinasan, atau Lainnya."
                )

            if visit_type == "Lainnya":
                destination_count = 0
            else:
                count_input = _import_text(values["Jumlah Lokasi Pos Tujuan"])
                if not count_input:
                    destination_count = 1
                else:
                    try:
                        numeric_count = float(count_input)
                    except ValueError as error:
                        raise ValueError("Jumlah Lokasi Pos Tujuan harus berupa bilangan bulat.") from error
                    if (
                        not math.isfinite(numeric_count)
                        or not numeric_count.is_integer()
                        or numeric_count < 0
                    ):
                        raise ValueError("Jumlah Lokasi Pos Tujuan harus berupa bilangan bulat non-negatif.")
                    destination_count = int(numeric_count)

            barcode = _import_text(values["Barcode"])
            if barcode and barcode in seen_barcodes:
                raise ValueError("Barcode duplikat di dalam file.")
            if barcode:
                seen_barcodes.add(barcode)

            vehicle_type, plate = _parse_import_vehicle(values["Kendaraan"])
            records.append(
                {
                    "line": row_number,
                    "nama": name,
                    "telepon": _import_text(values["Telepon"]) or None,
                    "alamat": _import_text(values["Alamat / PT"]) or None,
                    "barcode": barcode or None,
                    "tipe_kunjungan": visit_type,
                    "status": _import_text(values["Status"]) or "DALAM_KUNJUNGAN",
                    "vehicle_type": vehicle_type,
                    "plate": plate,
                    "destination_pos_name": _import_text(
                        row.get("Tujuan Kunjungan", "")
                    ),
                    "created_at": created_at,
                    "check_in_time": check_in_time,
                    "check_out_time": check_out_time,
                    "destination_count": destination_count,
                }
            )
        except ValueError as error:
            skipped += 1
            errors.append(f"Baris {row_number}: {error}")

    if not records:
        return {
            "imported": 0,
            "skipped": skipped,
            "errors": errors[:20],
            "message": f"Import selesai: 0 baris berhasil, {skipped} baris dilewati.",
        }

    try:
        pos_result = await db.execute(select(Pos).order_by(Pos.id_pos))
        available_positions = pos_result.scalars().all()
        default_pos = available_positions[0] if available_positions else None
        positions_by_name = {
            position.nama_pos.strip().casefold(): position
            for position in available_positions
        }
        if default_pos is None:
            retained_records = []
            for record in records:
                if record["destination_count"]:
                    skipped += 1
                    errors.append(
                        f"Baris {record['line']}: tidak ada Pos master untuk membuat tujuan kunjungan."
                    )
                else:
                    retained_records.append(record)
            records = retained_records
        else:
            for record in records:
                record["destination_pos"] = positions_by_name.get(
                    record["destination_pos_name"].casefold(),
                    default_pos,
                )

        supplied_barcodes = [record["barcode"] for record in records if record["barcode"]]
        existing_barcodes = set()
        for barcode_batch in _chunks(supplied_barcodes):
            result = await db.execute(
                select(Visit.kode_qr).where(Visit.kode_qr.in_(barcode_batch))
            )
            existing_barcodes.update(result.scalars().all())

        retained_records = []
        for record in records:
            if record["barcode"] and record["barcode"] in existing_barcodes:
                skipped += 1
                errors.append(f"Baris {record['line']}: Barcode sudah digunakan.")
            else:
                retained_records.append(record)
        records = retained_records

        used_barcodes = existing_barcodes | {
            record["barcode"] for record in records if record["barcode"]
        }
        for record in records:
            if record["barcode"]:
                continue
            generated_barcode = _new_import_qr()
            while generated_barcode in used_barcodes:
                generated_barcode = _new_import_qr()
            record["barcode"] = generated_barcode
            record["generated_barcode"] = True
            used_barcodes.add(generated_barcode)

        while records:
            generated_barcodes = [
                record["barcode"]
                for record in records
                if record.get("generated_barcode")
            ]
            existing_generated = set()
            for barcode_batch in _chunks(generated_barcodes):
                result = await db.execute(
                    select(Visit.kode_qr).where(Visit.kode_qr.in_(barcode_batch))
                )
                existing_generated.update(result.scalars().all())
            if not existing_generated:
                break

            for record in records:
                if (
                    record.get("generated_barcode")
                    and record["barcode"] in existing_generated
                ):
                    used_barcodes.add(record["barcode"])
                    generated_barcode = _new_import_qr()
                    while generated_barcode in used_barcodes:
                        generated_barcode = _new_import_qr()
                    record["barcode"] = generated_barcode
                    used_barcodes.add(generated_barcode)

        if not records:
            await db.rollback()
            return {
                "imported": 0,
                "skipped": skipped,
                "errors": errors[:20],
                "message": f"Import selesai: 0 baris berhasil, {skipped} baris dilewati.",
            }

        visitor_phones = sorted(
            {record["telepon"] for record in records if record["telepon"]}
        )
        visitor_names_without_phone = sorted(
            {record["nama"] for record in records if not record["telepon"]}
        )
        existing_visitors = []
        for phone_batch in _chunks(visitor_phones):
            result = await db.execute(
                select(Visitor).where(Visitor.telepon.in_(phone_batch))
            )
            existing_visitors.extend(result.scalars().all())
        for name_batch in _chunks(visitor_names_without_phone):
            result = await db.execute(
                select(Visitor).where(
                    Visitor.nama.in_(name_batch),
                    or_(Visitor.telepon.is_(None), Visitor.telepon == ""),
                )
            )
            existing_visitors.extend(result.scalars().all())
        visitor_by_key = {}
        for visitor in existing_visitors:
            key = _visitor_import_key(visitor.nama, visitor.telepon)
            visitor_by_key.setdefault(key, visitor)

        new_visitors = []
        for record in records:
            key = _visitor_import_key(record["nama"], record["telepon"])
            if key not in visitor_by_key:
                visitor = Visitor(
                    nama=record["nama"],
                    telepon=record["telepon"],
                    alamat=record["alamat"],
                )
                visitor_by_key[key] = visitor
                new_visitors.append(visitor)
            elif record["alamat"] and not visitor_by_key[key].alamat:
                visitor_by_key[key].alamat = record["alamat"]
        if new_visitors:
            db.add_all(new_visitors)
            await db.flush()

        plates = sorted({record["plate"] for record in records if record["plate"]})
        existing_vehicles = []
        for plate_batch in _chunks(plates):
            result = await db.execute(
                select(Vehicle).where(Vehicle.nomor_polisi.in_(plate_batch))
            )
            existing_vehicles.extend(result.scalars().all())
        vehicle_by_plate = {
            vehicle.nomor_polisi: vehicle
            for vehicle in existing_vehicles
            if vehicle.nomor_polisi
        }
        vehicle_by_type_without_plate = {}
        if any(record["vehicle_type"] and not record["plate"] for record in records):
            result = await db.execute(
                select(Vehicle)
                .where(Vehicle.nomor_polisi.is_(None))
                .order_by(Vehicle.id_kendaraan)
            )
            for vehicle in result.scalars().all():
                if vehicle.jenis_kendaraan:
                    vehicle_by_type_without_plate.setdefault(
                        vehicle.jenis_kendaraan.casefold(), vehicle
                    )

        new_vehicles = []
        for record in records:
            record["vehicle"] = None
            if record["plate"]:
                vehicle = vehicle_by_plate.get(record["plate"])
                if vehicle is None:
                    vehicle = Vehicle(
                        nomor_polisi=record["plate"],
                        jenis_kendaraan=record["vehicle_type"],
                    )
                    vehicle_by_plate[record["plate"]] = vehicle
                    new_vehicles.append(vehicle)
                elif record["vehicle_type"] and not vehicle.jenis_kendaraan:
                    vehicle.jenis_kendaraan = record["vehicle_type"]
                record["vehicle"] = vehicle
            elif record["vehicle_type"]:
                vehicle_key = record["vehicle_type"].casefold()
                vehicle = vehicle_by_type_without_plate.get(vehicle_key)
                if vehicle is None:
                    vehicle = Vehicle(jenis_kendaraan=record["vehicle_type"])
                    vehicle_by_type_without_plate[vehicle_key] = vehicle
                    new_vehicles.append(vehicle)
                record["vehicle"] = vehicle
        if new_vehicles:
            db.add_all(new_vehicles)
            await db.flush()

        visits = []
        destinations = []
        for record in records:
            visit_id = f"VIS-IMP-{uuid.uuid4().hex[:16].upper()}"
            visit = Visit(
                id_kunjungan=visit_id,
                id_pengunjung=visitor_by_key[
                    _visitor_import_key(record["nama"], record["telepon"])
                ].id_pengunjung,
                id_kendaraan=(
                    record["vehicle"].id_kendaraan if record["vehicle"] else None
                ),
                tipe_kunjungan=record["tipe_kunjungan"],
                status=record["status"],
                kode_qr=record["barcode"],
                jumlah_pengunjung=1,
                created_at=record["created_at"],
                check_in_time=record["check_in_time"],
                check_out_time=record["check_out_time"],
            )
            visits.append(visit)
            if record["destination_count"]:
                destinations.extend(
                    VisitDestination(
                        id_kunjungan=visit_id,
                        id_pos=record["destination_pos"].id_pos,
                        status="MENUNGGU",
                    )
                    for _ in range(record["destination_count"])
                )

        db.add_all(visits)
        await db.flush()
        if destinations:
            db.add_all(destinations)
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    imported = len(records)
    return {
        "imported": imported,
        "skipped": skipped,
        "errors": errors[:20],
        "message": f"Import selesai: {imported} baris berhasil, {skipped} baris dilewati.",
    }


@router.post("/visitors/{visit_id}/resolve-expired")
async def resolve_expired_visit(
    visit_id: str,
    data: ExpiredVisitResolution,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    resolution = data.status.strip().upper()
    note = data.catatan.strip()
    if resolution not in {"HILANG", "SELESAI"}:
        raise HTTPException(status_code=400, detail="Status harus HILANG atau SELESAI.")
    if not note:
        raise HTTPException(status_code=400, detail="Catatan admin wajib diisi.")

    visit = await db.get(Visit, visit_id)
    if visit is None:
        raise HTTPException(status_code=404, detail="Kunjungan tidak ditemukan.")
    if not _is_expired(visit.created_at):
        raise HTTPException(status_code=409, detail="Barcode kunjungan belum kedaluwarsa.")
    if visit.status not in {"DRAFT", "DALAM_KUNJUNGAN", "DALAM_LOKASI"}:
        raise HTTPException(status_code=409, detail="Status kunjungan sudah tidak aktif.")

    visit.status = resolution
    visit.check_out_time = datetime.now(timezone(timedelta(hours=7)))
    db.add(
        ActivityLog(
            id_kunjungan=visit.id_kunjungan,
            id_pengguna=admin.id_pengguna,
            id_pos=admin.id_pos,
            jenis_aksi=f"EXPIRED_{resolution}",
            status_hasil="SUKSES",
            keterangan=f"Dicatat oleh admin {admin.nama}. Catatan: {note}",
        )
    )
    await db.commit()
    return {"status": "success", "new_status": visit.status}


# ==========================================
# 4. ENDPOINT HASIL ANOMALI (Untuk halaman Deteksi Anomali)
# ==========================================
@router.get("/anomalies")
async def get_anomalies(
    month: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    selected_month = await _get_month_anomalies(month, db)
    pending_reviews = await _get_pending_security_anomalies(db, month)
    rows_by_period = {
        (
            item["identitas_pengunjung"],
            item.get("entry_month", item["periode_bulan"]),
        ): item
        for item in selected_month
    }
    for item in pending_reviews:
        rows_by_period[
            (item["identitas_pengunjung"], item.get("entry_month", item["periode_bulan"]))
        ] = item
    return sorted(
        rows_by_period.values(),
        key=lambda item: (
            item["status"] != "Anomali",
            -item["skor_anomali"],
            item["nama"],
            item["periode_bulan"],
        ),
    )


async def _get_month_anomalies(month: str, db: AsyncSession) -> list[dict]:
    try:
        calculated = await calculate_monthly_anomalies(month, db)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    visitor_ids = [item["identitas_pengunjung"] for item in calculated]
    actions = {}
    if visitor_ids:
        action_rows = await db.execute(
            select(AnomalyAction).where(
                AnomalyAction.periode_bulan == month,
                AnomalyAction.identitas_pengunjung.in_(visitor_ids),
            )
        )
        actions = {
            action.identitas_pengunjung: action
            for action in action_rows.scalars().all()
        }

    data = []
    for item in calculated:
        action = actions.get(item["identitas_pengunjung"])
        approved = action is not None and action.status_teguran == "Sudah ditegur"
        status = "Normal" if approved else item["status"]
        details = item["detail_kunjungan"]
        data.append(
            {
                # Kunci lama dipertahankan agar klien lama tetap kompatibel.
                "kode": item["kode_qr"],
                "skor": item["skor_anomali"],
                "is_anomaly": status == "Anomali",
                "kode_qr": item["kode_qr"],
                "nama": item["nama"],
                "nomor_telepon": item["nomor_telepon"],
                "frekuensi": item["frekuensi"],
                "skor_anomali": item["skor_anomali"],
                "status": status,
                "keterangan": item["keterangan"] if status == "Anomali" else "-",
                "status_teguran": (
                    action.status_teguran if action else "Belum ditegur"
                ),
                "catatan_teguran": action.catatan if approved else "",
                "ditindak_oleh": action.ditindak_oleh if approved else "",
                "catatan_security": action.catatan_security if action else "",
                "security_by": action.security_by if action else "",
                "security_visit_id": action.security_visit_id if action else "",
                "security_at": (
                    to_wib(action.security_at) if action and action.security_at else ""
                ),
                "identitas_pengunjung": item["identitas_pengunjung"],
                "periode_bulan": month,
                "nilai_kriteria": item["kriteria"],
                "detail_kunjungan": details,
            }
        )
    data.sort(
        key=lambda item: (
            item["status"] != "Anomali",
            -item["skor_anomali"],
            item["nama"],
        )
    )
    return data


async def _get_pending_security_anomalies(
    db: AsyncSession,
    selected_month: str,
) -> list[dict]:
    result = await db.execute(
        select(AnomalyAction).where(
            AnomalyAction.status_teguran == "Menunggu persetujuan"
        )
    )
    pending = []
    for action in result.scalars().all():
        rows = await _get_month_anomalies(action.periode_bulan, db)
        anomaly = next(
            (
                item
                for item in rows
                if item["identitas_pengunjung"] == action.identitas_pengunjung
                and item["status_teguran"] == "Menunggu persetujuan"
            ),
            None,
        )
        if anomaly is None:
            continue

        pending_item = dict(anomaly)
        pending_item["status"] = "Anomali"
        pending_item["is_anomaly"] = True
        pending_item["entry_month"] = action.periode_bulan
        if action.security_visit_id:
            visit_result = await db.execute(
                select(Visit, Visitor)
                .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
                .where(Visit.id_kunjungan == action.security_visit_id)
            )
            visit_row = visit_result.first()
            if visit_row is not None:
                visit, visitor = visit_row
                entry_time = visit.check_in_time or action.security_at
                if entry_time is not None:
                    if entry_time.tzinfo is None:
                        entry_time = entry_time.replace(tzinfo=timezone.utc)
                    pending_item["entry_month"] = entry_time.astimezone(
                        _IMPORT_TIMEZONE
                    ).strftime("%Y-%m")
                pending_item.update(
                    {
                        "kode": visit.kode_qr,
                        "kode_qr": visit.kode_qr,
                        "nama": visitor.nama,
                        "nomor_telepon": visitor.telepon,
                        "security_visit_id": visit.id_kunjungan,
                    }
                )
        if pending_item["entry_month"] == selected_month:
            pending.append(pending_item)
    return pending


@router.post("/anomalies/analyze")
async def analyze_anomalies(
    month: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    data = await _get_month_anomalies(month, db)
    return {
        "month": month,
        "total_pengunjung": len(data),
        "total_anomali": sum(item["is_anomaly"] for item in data),
    }


@router.post("/anomalies/{visitor_id}/action")
async def record_anomaly_action(
    visitor_id: int,
    month: str,
    data: AnomalyActionRequest,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    note = data.catatan.strip()
    if not note:
        raise HTTPException(status_code=400, detail="Catatan tindak lanjut wajib diisi.")

    rows = await _get_month_anomalies(month, db)
    target = next(
        (item for item in rows if item["identitas_pengunjung"] == visitor_id),
        None,
    )
    if target is None:
        raise HTTPException(
            status_code=404,
            detail="Pengunjung tidak memiliki kunjungan tervalidasi pada bulan tersebut.",
        )

    result = await db.execute(
        select(AnomalyAction).where(
            AnomalyAction.identitas_pengunjung == visitor_id,
            AnomalyAction.periode_bulan == month,
        )
    )
    action = result.scalars().first()
    if action is None:
        action = AnomalyAction(
            identitas_pengunjung=visitor_id,
            periode_bulan=month,
            skor_ki=target["skor_anomali"],
            status_teguran="Sudah ditegur",
            catatan=note,
            actor_role=admin.peran,
            ditindak_oleh=admin.nama,
        )
        db.add(action)
    else:
        action.skor_ki = target["skor_anomali"]
        action.status_teguran = "Sudah ditegur"
        action.catatan = note
        action.actor_role = admin.peran
        action.ditindak_oleh = admin.nama

    await db.commit()
    return {
        "identitas_pengunjung": visitor_id,
        "periode_bulan": month,
        "skor_ki": target["skor_anomali"],
        "status_teguran": "Sudah ditegur",
        "catatan_teguran": note,
        "ditindak_oleh": admin.nama,
        "status": "Normal",
    }


@router.get("/anomalies/export")
async def export_anomalies(
    month: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    data = await _get_month_anomalies(month, db)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Deteksi ARAS"
    headers = [
        "Kode QR",
        "Nama",
        "Nomor Telepon",
        "Frekuensi",
        "C1 Jenis Tamu",
        "C2 Waktu Kedatangan",
        "C3 Frekuensi Skor",
        "C4 Durasi Kunjungan",
        "C5 Jumlah Lokasi",
        "Skor Ki",
        "Status",
        "Keterangan",
        "Status Teguran",
        "Catatan Teguran",
        "Ditindak Oleh",
        "Detail Kunjungan",
    ]
    worksheet.append(headers)
    for cell in worksheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1769AA")
        cell.alignment = Alignment(horizontal="center")

    for item in data:
        kriteria = item["nilai_kriteria"]
        detail = " | ".join(
            (
                f'{visit["kode_qr"]}: {visit["tipe_kunjungan"] or "-"}, '
                f'masuk {visit["waktu_masuk"]}, keluar {visit["waktu_keluar"]}, '
                f'{visit["jumlah_lokasi"]} lokasi'
            )
            for visit in item["detail_kunjungan"]
        )
        row = [
            item["kode_qr"],
            item["nama"],
            item["nomor_telepon"],
            item["frekuensi"],
            kriteria["C1"],
            kriteria["C2"],
            kriteria["C3"],
            kriteria["C4"],
            kriteria["C5"],
            item["skor_anomali"],
            item["status"],
            item["keterangan"],
            item["status_teguran"],
            item["catatan_teguran"],
            item["ditindak_oleh"],
            detail,
        ]
        worksheet.append(
            [
                f"'{value}"
                if isinstance(value, str) and value.startswith(("=", "+", "-", "@"))
                else value
                for value in row
            ]
        )

    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    for column, width in {
        "A": 18,
        "B": 28,
        "C": 20,
        "D": 14,
        "E": 18,
        "F": 22,
        "G": 18,
        "H": 20,
        "I": 18,
        "J": 12,
        "K": 16,
        "L": 36,
        "M": 20,
        "N": 40,
        "O": 24,
        "P": 80,
    }.items():
        worksheet.column_dimensions[column].width = width

    output = BytesIO()
    workbook.save(output)
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="deteksi-aras-{month}.xlsx"'},
    )



@router.get("/mobile/visitors")
async def get_mobile_visitors_data(
    date_filter: str = Query(None, description="Format: YYYY-MM-DD"),
    db: AsyncSession = Depends(get_db)
):
    """
    Endpoint khusus Mobile App.
    Mengembalikan data summary (angka di atas) dan list pengunjung yang dikelompokkan.
    """
    # 1. Tentukan filter tanggal (default: hari ini WIB)
    wib = timezone(timedelta(hours=7))
    if date_filter:
        target_date = datetime.strptime(date_filter, "%Y-%m-%d").date()
    else:
        target_date = datetime.now(wib).date()

    # 2. Ambil semua data kunjungan pada tanggal tersebut (Join dengan Visitor & Vehicle)
    # Kita gunakan filter berdasarkan check_in_time atau created_at jika belum check-in
    # Untuk simplifikasi, kita filter berdasarkan created_at pada tanggal tersebut
    stmt = (
        select(Visit, Visitor, Vehicle)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        .outerjoin(Vehicle, Visit.id_kendaraan == Vehicle.id_kendaraan)
        .options(selectinload(Visit.tujuan))
        .where(func.date(Visit.created_at) == target_date)
        .order_by(desc(Visit.created_at))
    )
    
    result = await db.execute(stmt)
    rows = result.all()

    # 3. Siapkan variabel untuk menampung data & summary
    summary = {
        "all": len(rows),
        "area_kompleks": 0,
        "tujuan": 0,
        "selesai": 0,
        "tolak": 0
    }
    
    grouped_data = {
        "dalam_kunjungan": [], # Status DALAM_KUNJUNGAN
        "dalam_pos_tujuan": [], # Status DALAM_LOKASI
        "ditolak": [],          # Status DITOLAK
        "selesai": []           # Status SELESAI
    }

    for visit, visitor, vehicle in rows:
        # Hitung Summary
        if visit.status == "DALAM_KUNJUNGAN": summary["area_kompleks"] += 1
        elif visit.status == "DALAM_LOKASI": summary["tujuan"] += 1
        elif visit.status == "SELESAI": summary["selesai"] += 1
        elif visit.status == "DITOLAK": summary["tolak"] += 1

        # Format Data
        info_kendaraan = f"{vehicle.jenis_kendaraan} {vehicle.nomor_polisi}" if vehicle else "-"
        
        # Ambil tujuan pertama
        tujuan_str = "-"
        if visit.tujuan:
            tuj = visit.tujuan[0]
            # Gabungkan nama POS (jika ada) dan nama perusahaan (asumsi disimpan di 'tujuan')
            # Karena kita belum join ke tabel Pos di query ini, kita gunakan nama dari field 'tujuan' saja
            tujuan_str = tuj.tujuan or "-"
            
        item_data = {
            "id_kunjungan": visit.id_kunjungan,
            "nama": visitor.nama,
            "alamat": visitor.alamat or "-",
            "kendaraan": info_kendaraan,
            "tujuan": tujuan_str,
            "status": visit.status,
            "waktu": to_wib(visit.check_in_time, "%H:%M") if visit.check_in_time else "-"
        }

        # Masukkan ke grup yang sesuai
        if visit.status == "DALAM_KUNJUNGAN":
            grouped_data["dalam_kunjungan"].append(item_data)
        elif visit.status == "DALAM_LOKASI":
            grouped_data["dalam_pos_tujuan"].append(item_data)
        elif visit.status == "DITOLAK":
            grouped_data["ditolak"].append(item_data)
        elif visit.status == "SELESAI":
            grouped_data["selesai"].append(item_data)

    # 4. Return Response
    return {
        "tanggal": target_date.strftime("%Y-%m-%d"),
        "summary": summary,
        "data": grouped_data
    }


# LOG AKTIVITAS 
from app.models.log import ActivityLog
from app.models.user import User
from app.models.visitor import Pos, Visitor


@router.get("/logs")
async def get_activity_logs(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    search: str = Query(None, description="Cari Nama Pengunjung / Kode QR / Nama Security"),
    aksi: str = Query(None, description="Filter Jenis Aksi (misal: LOKASI_IN)"),
    status: str = Query(None, description="Filter Status (SUKSES / GAGAL)"),
    db: AsyncSession = Depends(get_db)
):
    offset = (page - 1) * limit

    # Base Query: Join Log dengan Visit, Visitor, User (Security), dan Pos
    stmt = (
        select(ActivityLog, Visit, Visitor, User, Pos)
        .join(Visit, ActivityLog.id_kunjungan == Visit.id_kunjungan)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        .join(User, ActivityLog.id_pengguna == User.id_pengguna)
        .outerjoin(Pos, ActivityLog.id_pos == Pos.id_pos) # Outerjoin jika Pos dihapus
    )
    
    # Filter Pencarian
    if search:
        search_filter = f"%{search}%"
        stmt = stmt.where(
            (Visitor.nama.ilike(search_filter)) | 
            (Visit.kode_qr.ilike(search_filter)) |
            (User.nama.ilike(search_filter))
        )

    # Filter Aksi & Status
    if aksi:
        stmt = stmt.where(ActivityLog.jenis_aksi == aksi)
    if status:
        stmt = stmt.where(ActivityLog.status_hasil == status)

    # Paginate by visit so one visitor's activity is never split across pages.
    matching_visits = (
        select(
            Visit.id_kunjungan,
            func.max(ActivityLog.waktu_scan).label("last_activity"),
        )
        .select_from(ActivityLog)
        .join(Visit, ActivityLog.id_kunjungan == Visit.id_kunjungan)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        .join(User, ActivityLog.id_pengguna == User.id_pengguna)
        .group_by(Visit.id_kunjungan)
    )
    if stmt.whereclause is not None:
        matching_visits = matching_visits.where(stmt.whereclause)
    total_data = (
        await db.execute(
            select(func.count()).select_from(matching_visits.subquery())
        )
    ).scalar() or 0
    total_pages = (total_data + limit - 1) // limit if total_data > 0 else 1

    page_visit_ids = (
        await db.execute(
            matching_visits
            .order_by(desc("last_activity"))
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()
    stmt = (
        stmt.where(ActivityLog.id_kunjungan.in_(page_visit_ids))
        .order_by(desc(ActivityLog.waktu_scan))
    )
    result = await db.execute(stmt)
    rows = result.all()

    data = []
    for log, visit, visitor, user, pos in rows:
        data.append({
            "id_log": log.id_log,
            "waktu_scan": to_wib(log.waktu_scan),
            "nama_pengunjung": visitor.nama,
            "kode_qr": visit.kode_qr,
            "security": user.nama,
            "lokasi_pos": pos.nama_pos if pos else "-",
            "jenis_aksi": log.jenis_aksi,
            "status_hasil": log.status_hasil,
            "keterangan": log.keterangan or "-"
        })

    return {
        "data": data,
        "meta": {
            "page": page,
            "limit": limit,
            "total_data": total_data,
            "total_pages": total_pages
        }
    }


# app/api/v1/endpoints/admin.py
from sqlalchemy import func, desc
from app.models.visitor import Visitor, Vehicle, Pos
from app.models.visit import Visit, VisitDestination

@router.get("/mobile/visitors")
async def get_mobile_visitors_data(
    date_filter: str = Query(None, description="Format: YYYY-MM-DD (default: hari ini)"),
    db: AsyncSession = Depends(get_db)
):
    """
    Endpoint khusus Mobile App untuk halaman Data Pengunjung.
    Mengembalikan summary (angka di atas) dan list dikelompokkan berdasarkan status.
    """
    # 1. Tentukan tanggal (Default: hari ini WIB)
    wib = timezone(timedelta(hours=7))
    if date_filter:
        target_date = datetime.strptime(date_filter, "%Y-%m-%d").date()
    else:
        target_date = datetime.now(wib).date()

    # 2. Query Data (Join dengan Visitor dan Vehicle)
    stmt = (
        select(Visit, Visitor, Vehicle)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        .outerjoin(Vehicle, Visit.id_kendaraan == Vehicle.id_kendaraan)
        .options(selectinload(Visit.tujuan))
        .where(func.date(Visit.created_at) == target_date)
        .order_by(desc(Visit.created_at))
    )
    
    result = await db.execute(stmt)
    rows = result.all()

    # 3. Inisialisasi Summary
    summary = {
        "all": len(rows),
        "area_kompleks": 0, # DALAM_KUNJUNGAN
        "tujuan": 0,        # DALAM_LOKASI
        "selesai": 0,       # SELESAI
        "tolak": 0          # DITOLAK
    }
    
    # 4. Inisialisasi Grouping (Sesuai UI Mobile)
    grouped_data = {
        "dalam_kunjungan": [], 
        "dalam_pos_tujuan": [], 
        "ditolak": [],          
        "selesai": []           
    }

    # 5. Loop Data & Masukkan ke Grup
    for visit, visitor, vehicle in rows:
        # -- Hitung Summary --
        if visit.status == "DALAM_KUNJUNGAN": summary["area_kompleks"] += 1
        elif visit.status == "DALAM_LOKASI": summary["tujuan"] += 1
        elif visit.status == "SELESAI": summary["selesai"] += 1
        elif visit.status == "DITOLAK": summary["tolak"] += 1

        # -- Format Data --
        info_kendaraan = f"{vehicle.jenis_kendaraan} {vehicle.nomor_polisi}" if vehicle else "-"
        
        # Ambil Tujuan (POS)
        tujuan_str = "-"
        if visit.tujuan:
            tuj = visit.tujuan[0]
            # Ambil nama POS dari tabel Pos (bisa juga di-join langsung di query utama)
            pos_stmt = select(Pos).where(Pos.id_pos == tuj.id_pos)
            pos_data = (await db.execute(pos_stmt)).scalars().first()
            
            if pos_data:
                tujuan_str = f"{pos_data.nama_pos}"
            if tuj.tujuan:
                tujuan_str += f" - {tuj.tujuan}"

        item_data = {
            "id_kunjungan": visit.id_kunjungan,
            "nama": visitor.nama,
            "alamat": visitor.alamat or "-",
            "kendaraan": info_kendaraan,
            "tujuan": tujuan_str,
            "status": visit.status,
            # Tambahan info waktu jika dibutuhkan mobile
            "waktu_masuk": to_wib(visit.check_in_time, "%H:%M") if visit.check_in_time else "-"
        }

        # -- Masukkan ke Grup --
                # Anggap DRAFT dan DALAM_KUNJUNGAN sebagai area kompleks/antrian
        if visit.status in ["DRAFT", "DALAM_KUNJUNGAN"]:
            grouped_data["dalam_kunjungan"].append(item_data)
        elif visit.status == "DALAM_LOKASI":
            grouped_data["dalam_pos_tujuan"].append(item_data)
        elif visit.status == "DITOLAK":
            grouped_data["ditolak"].append(item_data)
        elif visit.status == "SELESAI":
            grouped_data["selesai"].append(item_data)

    # 6. Return Response
    return {
        "tanggal": target_date.strftime("%Y-%m-%d"),
        "summary": summary,
        "data": grouped_data
    }