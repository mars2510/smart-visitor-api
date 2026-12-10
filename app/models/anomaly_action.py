from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from app.core.database import Base


class AnomalyAction(Base):
    __tablename__ = "anomaly_actions"
    __table_args__ = (
        UniqueConstraint(
            "identitas_pengunjung",
            "periode_bulan",
            name="uq_anomaly_action_visitor_month",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    identitas_pengunjung = Column(
        Integer, ForeignKey("pengunjung.id_pengunjung"), nullable=False, index=True
    )
    periode_bulan = Column(String(7), nullable=False, index=True)
    skor_ki = Column(Float, nullable=False)
    status_teguran = Column(String, nullable=False, default="Sudah ditegur")
    catatan = Column(Text, nullable=False)
    actor_role = Column(String, nullable=False)
    ditindak_oleh = Column(String, nullable=False)
    catatan_security = Column(Text, nullable=True)
    security_by = Column(String, nullable=True)
    security_visit_id = Column(
        String, ForeignKey("kunjungan.id_kunjungan"), nullable=True
    )
    security_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
