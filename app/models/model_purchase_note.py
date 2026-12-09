from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text

from app.database import Base


class PurchaseNote(Base):
    __tablename__ = "purchase_notes"
    __table_args__ = (Index("ix_purchase_notes_enterprise_date", "enterprise_id", "ordered_at"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    enterprise_id = Column(Integer, ForeignKey("enterprises.id", ondelete="CASCADE"), nullable=False, index=True)
    supplier_id = Column(Integer, ForeignKey("fournisseurs.id", ondelete="SET NULL"), nullable=True)
    supplier_name = Column(String(180), nullable=True)
    product_name = Column(String(180), nullable=False)
    quantity = Column(Integer, nullable=False)
    characteristics = Column(Text, nullable=True)
    comment = Column(Text, nullable=True)
    supplier_address = Column(String(500), nullable=True)
    stock_product_id = Column(Integer, ForeignKey("produits.id", ondelete="SET NULL"), nullable=True)
    stock_added_at = Column(DateTime, nullable=True)
    ordered_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
