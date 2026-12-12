from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
from app.models.model_app_download import AppDownloadSetting
from app.models.model_user import User
from app.schemas.app_download_schema import (
    SUPPORTED_PLATFORMS,
    AppDownloadCatalogOut,
    AppDownloadOut,
    AppDownloadUpdate,
)
from app.utils.security import require_super_user


router = APIRouter(prefix="/app-downloads", tags=["App downloads"])
ANDROID_RELEASE_PATH = Path(__file__).resolve().parents[2] / "upload" / "app_releases" / "trade-care-android.apk"


def _default_platform(platform: str) -> AppDownloadOut:
    return AppDownloadOut(platform=platform, enabled=False)


def _catalog(
    db: Session,
    *,
    resolve_hosted_url: bool = True,
) -> AppDownloadCatalogOut:
    rows = {
        row.platform: AppDownloadOut.model_validate(row)
        for row in db.query(AppDownloadSetting)
        .filter(AppDownloadSetting.platform.in_(SUPPORTED_PLATFORMS))
        .all()
    }
    android = rows.get("android", _default_platform("android"))
    if resolve_hosted_url and android.download_mode == "hosted":
        base_url = settings.PUBLIC_BASE_URL.rstrip("/")
        android = android.model_copy(
            update={"download_url": f"{base_url}/app-downloads/public/android/file"}
        )
    return AppDownloadCatalogOut(
        android=android,
        windows=rows.get("windows", _default_platform("windows")),
    )


@router.get("/public/android/file", include_in_schema=True)
def download_hosted_android_release(db: Session = Depends(get_db)):
    setting = db.query(AppDownloadSetting).filter(
        AppDownloadSetting.platform == "android",
        AppDownloadSetting.enabled.is_(True),
        AppDownloadSetting.download_mode == "hosted",
    ).first()
    if setting is None:
        raise HTTPException(status_code=404, detail="Aucune version Android hébergée n'est publiée.")
    if not ANDROID_RELEASE_PATH.is_file():
        raise HTTPException(status_code=404, detail="Le fichier APK de la version publiée est introuvable.")
    return FileResponse(
        path=ANDROID_RELEASE_PATH,
        filename="trade-care-android.apk",
        media_type="application/vnd.android.package-archive",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@router.get("/public", response_model=AppDownloadCatalogOut)
def get_public_app_downloads(
    response: Response,
    db: Session = Depends(get_db),
):
    # Une application qui revient au premier plan doit voir immédiatement une
    # nouvelle version publiée depuis le dashboard.
    response.headers["Cache-Control"] = "no-store"
    return _catalog(db)


@router.get("/admin", response_model=AppDownloadCatalogOut)
def get_app_download_settings(
    db: Session = Depends(get_db),
    _: User = Depends(require_super_user),
):
    return _catalog(db, resolve_hosted_url=False)


@router.put("/admin/{platform}", response_model=AppDownloadOut)
def update_app_download_setting(
    platform: str,
    payload: AppDownloadUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_super_user),
):
    platform = platform.strip().lower()
    if platform not in SUPPORTED_PLATFORMS:
        raise HTTPException(status_code=404, detail="Plateforme non prise en charge")
    if platform != "android" and payload.download_mode == "hosted":
        raise HTTPException(status_code=422, detail="Le téléchargement hébergé est réservé à Android.")
    if payload.enabled and payload.download_mode == "hosted" and not ANDROID_RELEASE_PATH.is_file():
        raise HTTPException(status_code=409, detail="Téléversez d'abord l'APK vers upload/app_releases/trade-care-android.apk.")

    setting = (
        db.query(AppDownloadSetting)
        .filter(AppDownloadSetting.platform == platform)
        .first()
    )
    if setting is None:
        setting = AppDownloadSetting(platform=platform)
        db.add(setting)

    # Un client d'administration plus ancien ne connaît pas download_mode :
    # son omission ne doit pas rétablir silencieusement l'ancien lien externe.
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(setting, field, value)
    setting.updated_at = datetime.utcnow()
    setting.updated_by_user_id = current_user.id

    db.commit()
    db.refresh(setting)
    return setting
