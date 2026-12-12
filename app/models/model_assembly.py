"""Assemblages préparés sans consommation implicite de stock."""
from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from app.database import Base


class Assembly(Base):
    __tablename__ = "stock_assemblies"
    __table_args__ = (CheckConstraint("status IN ('draft', 'validated', 'cancelled')", name="ck_stock_assemblies_status"),)

    id = Column(Integer, primary_key=True)
    enterprise_id = Column(Integer, ForeignKey("enterprises.id", ondelete="CASCADE"), nullable=False, index=True)
    target_unit_id = Column(Integer, nullable=False)
    component_unit_ids = Column(JSON, nullable=False)
    snapshot = Column(JSON, nullable=False)
    status = Column(String(20), nullable=False, default="draft")
    notes = Column(Text, nullable=True)
    created_by_name = Column(String(180), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    validated_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)


class AssemblyUnit(Base):
    """Indexed snapshot links survive logical stock cleanup."""
    __tablename__ = "stock_assembly_units"
    __table_args__ = (UniqueConstraint("assembly_id", "unit_id", name="uq_stock_assembly_unit"),)
    id = Column(Integer, primary_key=True)
    assembly_id = Column(Integer, ForeignKey("stock_assemblies.id", ondelete="CASCADE"), nullable=False, index=True)
    unit_id = Column(Integer, nullable=False, index=True)
    product_id = Column(Integer, nullable=False, index=True)
