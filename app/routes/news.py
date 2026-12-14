from datetime import datetime, timezone
import json
from http.client import HTTPConnection
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
from app.models.model_news import News, NewsRead
from app.utils.security import get_active_user, require_super_user

router = APIRouter(prefix="/news", tags=["Trade Care news"])


class Change(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    fr: str = Field(min_length=1, max_length=600)
    en: str = Field(default="", max_length=600)
    target: str = Field(default="", max_length=64, pattern=r"^[a-z_]*$")


class Publication(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    kind: Literal["release", "announcement", "maintenance", "event", "upcoming", "warning"]
    version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$", max_length=32)
    title: str = Field(min_length=1, max_length=150)
    title_en: str = Field(default="", max_length=150)
    changes: list[Change] = Field(min_length=1, max_length=40)
    popup: bool = True
    priority: bool = False
    expires: AwareDatetime | None = None


class Edit(Publication):
    id: int | None = None
    publish: bool = False
    schedule: AwareDatetime | None = None


def _actor(user):
    return f"{'main' if user.is_main_user else 'sub'}:{user.id}"


def _item(row):
    return dict(row.payload, id=row.id, published=row.published_at.isoformat() + "Z"
                if row.published_at else None)


@router.post("/translate")
def translate(data: Publication, user=Depends(require_super_user)):
    """LibreTranslate runs on the API host. Never send content to a client-supplied URL."""
    result = data.model_dump(mode="json")
    pairs = [(result, "title", "title_en")] + [(item, "fr", "en") for item in result["changes"]]
    missing = [(item, fr, en) for item, fr, en in pairs if not item[en]]
    if not missing:
        return result
    if not settings.NEWS_TRANSLATION_PORT:
        raise HTTPException(503, "Traduction locale non configurée. Complétez les champs anglais.")
    connection = HTTPConnection("127.0.0.1", settings.NEWS_TRANSLATION_PORT, timeout=25)
    try:
        connection.request("POST", "/translate", json.dumps({
            "q": [item[fr] for item, fr, en in missing],
            "source": "fr", "target": "en", "format": "text"
        }), {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError()
        texts = json.loads(response.read())["translatedText"]
        if not isinstance(texts, list) or len(texts) != len(missing):
            raise ValueError()
        for (item, fr, en), text in zip(missing, texts):
            if not isinstance(text, str) or not text.strip():
                raise ValueError()
            item[en] = text.strip()
        return result
    except Exception as exc:
        raise HTTPException(502, "Traduction indisponible. Complétez les champs anglais.") from exc
    finally:
        connection.close()


@router.get("/admin")
def admin(db: Session = Depends(get_db), user=Depends(require_super_user)):
    counts = dict(db.query(NewsRead.news_id, func.count()).group_by(NewsRead.news_id).all())
    return [dict(_item(row), reads=counts.get(row.id, 0))
            for row in db.query(News).order_by(News.id.desc())]


@router.post("/admin")
def save(data: Edit, db: Session = Depends(get_db), user=Depends(require_super_user)):
    row = db.get(News, data.id) if data.id is not None else News()
    if row is None:
        raise HTTPException(404, "Publication introuvable")
    if row.published_at and row.published_at <= datetime.utcnow():
        raise HTTPException(409, "Publication déjà diffusée")
    if (data.kind == "release") != bool(data.version):
        raise HTTPException(422, "Version attendue uniquement pour une mise à jour")
    if row.revisions and data.version != row.release:
        raise HTTPException(422, "La version générée ne peut pas être modifiée")
    when = data.schedule or datetime.now(timezone.utc)
    if data.publish and data.expires and data.expires <= max(when, datetime.now(timezone.utc)):
        raise HTTPException(422, "Expiration invalide")
    row.payload = data.model_dump(mode="json", exclude={"id", "publish", "schedule"})
    row.release = data.version
    row.published_at = when.astimezone(timezone.utc).replace(tzinfo=None) if data.publish else None
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Cette version a déjà une annonce")
    return _item(row)


@router.get("")
def feed(version: str = "", pending: bool = False, db: Session = Depends(get_db),
         user=Depends(get_active_user)):
    now = datetime.utcnow()
    query = db.query(News, NewsRead.actor).outerjoin(
        NewsRead, (NewsRead.news_id == News.id) & (NewsRead.actor == _actor(user))
    ).filter(News.published_at <= now)
    if pending:
        query = query.filter(NewsRead.actor.is_(None), (News.release.is_(None)) | (News.release == version))
    items = []
    for row, actor in query.order_by(News.published_at.desc(), News.id.desc()):
        item = _item(row)
        expired = bool(item.get("expires") and datetime.fromisoformat(
            item["expires"].replace("Z", "+00:00")) <= datetime.now(timezone.utc))
        if pending and (expired or not item["popup"]):
            continue
        items.append(dict(item, read=bool(actor), expired=expired))
    return sorted(items, key=lambda i: not i["priority"]) if pending else items


@router.post("/{news_id}/read")
def mark_read(news_id: int, db: Session = Depends(get_db), user=Depends(get_active_user)):
    row = db.get(News, news_id)
    if not row or not row.published_at or row.published_at > datetime.utcnow():
        raise HTTPException(404)
    key = (news_id, _actor(user))
    if db.get(NewsRead, key) is None:
        db.add(NewsRead(news_id=news_id, actor=key[1]))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if db.get(NewsRead, key) is None:
                raise
    return {"ok": True}
