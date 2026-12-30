from sqlalchemy import Column, ForeignKey, Integer, String, Float, DateTime, Numeric, CheckConstraint
from datetime import datetime
from app.database import Base
from sqlalchemy.orm import relationship

class CashEnvelope(Base):
    __tablename__ = "cash_envelopes"
    id = Column(Integer, primary_key=True)
    enterprise_id = Column(Integer, ForeignKey("enterprises.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(90), nullable=False)
    amount = Column(Numeric(16, 2), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Depense(Base):
    __tablename__ = "depenses"
    __table_args__ = (CheckConstraint("payment_id IS NULL OR envelope_id IS NULL", name="ck_expense_one_source"),)
    payment_id = Column(Integer, ForeignKey("paiements.id"), index=True)
    envelope_id = Column(Integer, ForeignKey("cash_envelopes.id"), index=True)

    id = Column(Integer, primary_key=True, index=True)
    libelle = Column(String, nullable=False)
    montant = Column(Float, nullable=False)
    categorie = Column(String, default="Divers")  # Exemples : Loyer, Internet, Transport, Salaires
    date_depense = Column(DateTime, default=datetime.utcnow)
    
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    enterprise_id = Column(Integer, ForeignKey("enterprises.id"), nullable=True, index=True)
    user = relationship("User", backref="depenses")
