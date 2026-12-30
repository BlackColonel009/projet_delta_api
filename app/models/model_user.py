from sqlalchemy import Column, Float, Integer, String, Boolean, ForeignKey
from sqlalchemy.orm import relationship
from app.database import Base
from sqlalchemy import DateTime, JSON
from datetime import datetime

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, nullable=False, index=True)
    password_hash = Column(String, nullable=False)
    is_main_user = Column(Boolean, default=True)
    is_superuser = Column(Boolean, default=False)  # ✅ Nouvelle colonne
    avatar_url = Column(String, nullable=True)
    bio = Column(String, nullable=True)
    username = Column(String, nullable=True)
    societe_ou_entreprise = Column(String, nullable=True)
    account_type = Column(String, default="basic")
    created_at = Column(DateTime, default=datetime.utcnow)
    devise = Column(String, default="€")
    telephone = Column(String, nullable=True)
    logo_entreprise = Column(String, nullable=True)
    addresse = Column(String, nullable=True)
    nif = Column(String, unique=True, nullable=True)
    tva = Column(Float, default=0.18, nullable=False)  # par exemple 18%
    parent_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    facture_color = Column(String, default="#5C6BC0")  # Par exemple un bleu doux
    app_theme = Column(String(32), default="tradecare", nullable=False)
    theme_mode = Column(String(16), default="system", nullable=False)
    interface_language = Column(String(5), default="fr", nullable=False)
    privacy_policy_version = Column(String(32), nullable=True)
    privacy_policy_accepted_at = Column(DateTime, nullable=True)
    privacy_policy_language = Column(String(5), nullable=True)
    daily_report_reminder_enabled = Column(Boolean, default=False, nullable=False)
    daily_report_reminder_hour = Column(Integer, default=18, nullable=False)
    daily_report_reminder_minute = Column(Integer, default=0, nullable=False)
    daily_report_weekdays = Column(Integer, default=127, nullable=False)
    daily_report_vibrate = Column(Boolean, default=False, nullable=False)
    daily_report_reset_revision = Column(Integer, default=0, nullable=False)
    daily_report_reminder_revision = Column(Integer, default=0, nullable=False)
    daily_report_reminder_updated_at = Column(DateTime, nullable=True)
    daily_report_alarm_sound = Column(
        String(32), default="signature", nullable=False
    )
    daily_report_alarm_sound_revision = Column(Integer, default=0, nullable=False)
    report_sharing_enabled = Column(Boolean, default=True, nullable=False)
    session_lock_minutes = Column(Integer, default=0, nullable=False)
    session_lock_configured = Column(Boolean, default=False, nullable=False)
    session_lock_password_hash = Column(String, nullable=True)


    sub_users = relationship("SubUser", back_populates="parent_user", cascade="all, delete")

    historiques = relationship("Historique", back_populates="user", overlaps="historiques_user")
    historiques_user = relationship("Historique", foreign_keys="[Historique.user_id]", overlaps="historiques")

    depots = relationship(
        "Depot",
        back_populates="user",
        foreign_keys="[Depot.user_id]",
    )
    depot_services = relationship("DepotService", back_populates="user")
    depot_tarifs = relationship("DepotTarif", back_populates="user")
    factures_depot = relationship(
        "FactureDepot",
        back_populates="user",
        foreign_keys="[FactureDepot.user_id]",
    )
    subscriptions = relationship(
        "Subscription",
        back_populates="user",
        cascade="all, delete-orphan"
    )


    

    
class SubUser(Base):
    __tablename__ = "sub_users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, nullable=False)
    password_hash = Column(String, nullable=False)
    role = Column(String, nullable=False)
    page_access = Column(JSON, nullable=True)
    avatar_url = Column(String, nullable=True)
    bio = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    telephone = Column(String, nullable=True)
    devise = Column(String(10), nullable=True)
    tva = Column(Float, default=0.18, nullable=False)  # par exemple 18%
    nif = Column(String, unique=True, nullable=True)
    addresse = Column(String, nullable=True)
    session_lock_minutes = Column(Integer, default=0, nullable=False)
    session_lock_configured = Column(Boolean, default=False, nullable=False)
    session_lock_password_hash = Column(String, nullable=True)
    interface_language = Column(String(5), default="fr", nullable=False)


    parent_user_id = Column(Integer, ForeignKey("users.id"))
    parent_user = relationship("User", back_populates="sub_users")

    historiques = relationship("Historique", back_populates="sub_user", overlaps="historiques_sub")
    historiques_sub = relationship("Historique", foreign_keys="[Historique.sub_user_id]", overlaps="historiques")



# ✅ À placer tout en bas du fichier, après les classes
from sqlalchemy.orm import relationship

User.rapports = relationship("Rapport", back_populates="user", lazy="dynamic")
SubUser.rapports = relationship("Rapport", back_populates="sub_user", lazy="dynamic")
