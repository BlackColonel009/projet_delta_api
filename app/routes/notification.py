# ✅ app/routes/notification.py
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_
from sqlalchemy.orm import Session
from typing import List
from datetime import datetime, timedelta
from app.models.model_notification import Notification
from app.models.model_user import User
from app.schemas.notification_schema import (
    CompanyAlarmSoundUpdate,
    CompanyReminderOut,
    CompanyReminderUpdate,
    NotificationCreate,
    NotificationOut,
)
from app.utils.permissions import All_required
from app.database import get_db
from app.services.enterprise_service import actor_enterprise_id, actor_owner_id, enterprise_scope_filter

router = APIRouter(prefix="/notifications", tags=["Notifications"])

_COMPANY_ALARM_TEST_TITLE = "__trade_care_company_alarm_test__"
_COMPANY_ALARM_DELAY_SECONDS = 5
_COMPANY_ALARM_VALIDITY_MINUTES = 2


def _company_owner(db: Session, current_user) -> User:
    if current_user.is_main_user:
        return current_user
    owner = db.query(User).filter(User.id == current_user.parent_user_id).first()
    if not owner:
        raise HTTPException(status_code=404, detail="Entreprise introuvable")
    return owner


def _can_manage_company_settings(current_user) -> bool:
    if current_user.is_main_user:
        return True
    return str(getattr(current_user, "role", "")).strip().lower() == "admin"


def _reminder_payload(owner: User, actor) -> dict:
    return {
        "preference_key": f"{owner.id}:{'owner' if actor.is_main_user else 'member'}:{actor.id}",
        "weekdays": getattr(owner, "daily_report_weekdays", 127) or 127,
        "vibrate": bool(getattr(owner, "daily_report_vibrate", False)),
        "reset_revision": getattr(owner, "daily_report_reset_revision", 0) or 0,
        "enabled": bool(owner.daily_report_reminder_enabled),
        "hour": owner.daily_report_reminder_hour,
        "minute": owner.daily_report_reminder_minute,
        "sound_id": getattr(
            owner, "daily_report_alarm_sound", "signature"
        ) or "signature",
        "sound_revision": getattr(
            owner, "daily_report_alarm_sound_revision", 0
        ) or 0,
        "revision": owner.daily_report_reminder_revision,
        "updated_at": owner.daily_report_reminder_updated_at,
    }


def _alarm_test_payload(event: Notification) -> dict:
    requested_at = event.created_at or datetime.utcnow()
    trigger_at = requested_at + timedelta(seconds=_COMPANY_ALARM_DELAY_SECONDS)
    expires_at = requested_at + timedelta(minutes=_COMPANY_ALARM_VALIDITY_MINUTES)

    def utc_iso(value: datetime) -> str:
        return f"{value.isoformat()}Z"

    return {
        "event_id": event.id,
        "requested_at": utc_iso(requested_at),
        "trigger_at": utc_iso(trigger_at),
        "expires_at": utc_iso(expires_at),
        "requested_by": event.sub_user_name,
    }

@router.get("/", response_model=List[NotificationOut])
def get_notifications(
    unread_only: bool = True,
    limit: int = 50,
    offset: int = 0,
    max_age_days: int | None = None,
    search: str | None = Query(None, max_length=200),
    db: Session = Depends(get_db),
    current_user = Depends(All_required())
):
    # Les alertes système sont réservées au compte principal. L'historique
    # complet reste toutefois consultable par les membres de l'entreprise.
    if unread_only and not current_user.is_main_user:
        return []

    safe_limit = max(1, min(limit, 100))
    safe_offset = max(0, offset)
    query = db.query(Notification).filter(
        enterprise_scope_filter(Notification, current_user),
        Notification.titre != _COMPANY_ALARM_TEST_TITLE,
    )
    if unread_only:
        query = query.filter(Notification.is_read.is_(False))
    if max_age_days is not None:
        safe_days = max(1, min(max_age_days, 30))
        query = query.filter(
            Notification.created_at >= datetime.utcnow() - timedelta(days=safe_days)
        )
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(or_(
            Notification.titre.ilike(term),
            Notification.message.ilike(term),
            Notification.sub_user_name.ilike(term),
            Notification.sub_user_role.ilike(term),
        ))

    return (
        query.order_by(
            Notification.created_at.asc()
            if unread_only
            else Notification.created_at.desc()
        )
        .offset(safe_offset)
        .limit(safe_limit)
        .all()
    )

@router.post("/", response_model=NotificationOut)
def create_notification(
    data: NotificationCreate,
    db: Session = Depends(get_db),
    current_user = Depends(All_required())
):
    parent_id = actor_owner_id(current_user)

    notif = Notification(
        titre=data.titre,
        message=data.message,
        parent_user_id=parent_id,
        enterprise_id=actor_enterprise_id(current_user),
        user_id=None if current_user.is_main_user else current_user.id,
        sub_user_id=current_user.id if not current_user.is_main_user else None,
        sub_user_name=current_user.username if not current_user.is_main_user else None,
        sub_user_role=current_user.role if not current_user.is_main_user else None,
        # Une action du compte principal est déjà confirmée localement. On la
        # conserve pour l'historique sans la lui renvoyer au prochain polling.
        is_read=current_user.is_main_user,
    )
    db.add(notif)
    db.commit()
    db.refresh(notif)
    return notif


@router.get("/daily-reminder", response_model=CompanyReminderOut)
def get_company_daily_reminder(
    db: Session = Depends(get_db),
    current_user=Depends(All_required()),
):
    """Réglage commun lu par chaque appareil de la même entreprise."""
    return _reminder_payload(_company_owner(db, current_user), current_user)


@router.put("/daily-reminder", response_model=CompanyReminderOut)
def update_company_daily_reminder(
    data: CompanyReminderUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(All_required()),
):
    if not _can_manage_company_settings(current_user):
        raise HTTPException(
            status_code=403,
            detail="Seuls les administrateurs peuvent modifier les paramètres.",
        )

    owner = _company_owner(db, current_user)
    owner.daily_report_reminder_enabled = data.enabled
    owner.daily_report_reminder_hour = data.hour
    owner.daily_report_reminder_minute = data.minute
    if data.weekdays is not None:
        owner.daily_report_weekdays = data.weekdays
    if data.vibrate is not None:
        owner.daily_report_vibrate = data.vibrate
    owner.daily_report_reminder_revision = (
        owner.daily_report_reminder_revision or 0
    ) + 1
    owner.daily_report_reminder_updated_at = datetime.utcnow()
    db.commit()
    db.refresh(owner)
    return _reminder_payload(owner, current_user)


@router.put("/daily-reminder/reset", response_model=CompanyReminderOut)
def reset_company_alarm(db: Session = Depends(get_db), current_user=Depends(All_required())):
    """Revenir au planning commun sur tous les appareils à la prochaine synchro."""
    if not _can_manage_company_settings(current_user):
        raise HTTPException(status_code=403, detail="Réservé aux administrateurs.")
    owner = _company_owner(db, current_user)
    owner.daily_report_reminder_revision += 1
    owner.daily_report_reset_revision = owner.daily_report_reminder_revision
    owner.daily_report_alarm_sound_revision += 1
    owner.daily_report_reminder_updated_at = datetime.utcnow()
    db.commit()
    db.refresh(owner)
    return _reminder_payload(owner, current_user)


@router.put("/daily-reminder/sound", response_model=CompanyReminderOut)
def update_company_alarm_sound(
    data: CompanyAlarmSoundUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(All_required()),
):
    """Applique une sonnerie à tous les appareils de l'entreprise."""
    if not _can_manage_company_settings(current_user):
        raise HTTPException(
            status_code=403,
            detail=(
                "Seul un administrateur peut appliquer une sonnerie "
                "à toute l’entreprise."
            ),
        )

    owner = _company_owner(db, current_user)
    owner.daily_report_alarm_sound = data.sound_id
    owner.daily_report_alarm_sound_revision = (
        getattr(owner, "daily_report_alarm_sound_revision", 0) or 0
    ) + 1
    owner.daily_report_reminder_revision = (
        owner.daily_report_reminder_revision or 0
    ) + 1
    owner.daily_report_reminder_updated_at = datetime.utcnow()
    db.commit()
    db.refresh(owner)
    return _reminder_payload(owner, current_user)


@router.post("/daily-reminder/test", response_model=dict)
def trigger_company_alarm_test(
    db: Session = Depends(get_db),
    current_user=Depends(All_required()),
):
    """Diffuse un test aux appareils actifs de la même entreprise."""
    if not _can_manage_company_settings(current_user):
        raise HTTPException(
            status_code=403,
            detail="Seuls les administrateurs peuvent tester l’alarme.",
        )

    owner = _company_owner(db, current_user)
    actor_name = (
        getattr(current_user, "username", None)
        or getattr(current_user, "email", None)
        or "Administrateur"
    )
    event = Notification(
        titre=_COMPANY_ALARM_TEST_TITLE,
        message="Test de l’alarme d’entreprise",
        parent_user_id=owner.id,
        enterprise_id=actor_enterprise_id(current_user),
        user_id=None if current_user.is_main_user else current_user.id,
        sub_user_id=None if current_user.is_main_user else current_user.id,
        sub_user_name=actor_name,
        sub_user_role=getattr(current_user, "role", None),
        # Événement technique : il ne doit pas créer de badge ni apparaître
        # dans le centre de notifications.
        is_read=True,
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return _alarm_test_payload(event)


@router.get("/daily-reminder/test/latest", response_model=dict)
def get_latest_company_alarm_test(
    db: Session = Depends(get_db),
    current_user=Depends(All_required()),
):
    """Retourne le dernier test afin que chaque session active le consomme."""
    owner = _company_owner(db, current_user)
    event = (
        db.query(Notification)
        .filter(
            enterprise_scope_filter(Notification, current_user),
            Notification.titre == _COMPANY_ALARM_TEST_TITLE,
        )
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .first()
    )
    return {"event": _alarm_test_payload(event) if event else None}

# 🔄 Marquer une notification comme lue
@router.put("/{notif_id}/mark-as-read")
def mark_notification_as_read(
    notif_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(All_required()),
):
    if not current_user.is_main_user:
        raise HTTPException(
            status_code=403,
            detail="Seul le compte principal peut gérer les notifications.",
        )

    notif = db.query(Notification).filter(
        Notification.id == notif_id,
        enterprise_scope_filter(Notification, current_user),
    ).first()
    if not notif:
        raise HTTPException(status_code=404, detail="Notification non trouvée")

    notif.is_read = True
    db.commit()
    return {"message": "Notification marquée comme lue"}
