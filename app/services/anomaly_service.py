from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.models.visit import Visit
from app.models.visitor import Visitor
from app.services.aras import calculate_aras


def month_bounds(month: str) -> tuple[datetime, datetime]:
    try:
        selected = datetime.strptime(month, "%Y-%m")
    except ValueError as error:
        raise ValueError("Format bulan harus YYYY-MM.") from error
    if selected.strftime("%Y-%m") != month:
        raise ValueError("Format bulan harus YYYY-MM.")

    start_local = selected.replace(tzinfo=timezone(timedelta(hours=7)))
    next_month = (
        start_local.replace(year=start_local.year + 1, month=1)
        if start_local.month == 12
        else start_local.replace(month=start_local.month + 1)
    )
    return start_local.astimezone(timezone.utc), next_month.astimezone(timezone.utc)


def _to_wib(value: datetime | None) -> str:
    if value is None:
        return "-"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M")


async def calculate_monthly_anomalies(
    month: str,
    db: AsyncSession,
) -> list[dict]:
    start, end = month_bounds(month)
    result = await db.execute(
        select(Visit, Visitor)
        .join(Visitor, Visit.id_pengunjung == Visitor.id_pengunjung)
        .options(selectinload(Visit.tujuan))
        .where(Visit.check_in_time >= start, Visit.check_in_time < end)
        .order_by(Visit.check_in_time)
    )
    rows = result.all()
    calculator_input = [
        {
            "id_pengunjung": visitor.id_pengunjung,
            "nama": visitor.nama,
            "nomor_telepon": visitor.telepon,
            "kode_qr": visit.kode_qr,
            "tipe_kunjungan": visit.tipe_kunjungan,
            "check_in_time": visit.check_in_time,
            "check_out_time": visit.check_out_time,
            "jumlah_lokasi": len(visit.tujuan or []),
            "detail": {
                "kode_qr": visit.kode_qr,
                "tipe_kunjungan": visit.tipe_kunjungan,
                "waktu_masuk": _to_wib(visit.check_in_time),
                "waktu_keluar": _to_wib(visit.check_out_time),
                "jumlah_lokasi": len(visit.tujuan or []),
            },
        }
        for visit, visitor in rows
    ]
    return calculate_aras(calculator_input)
