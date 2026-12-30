"""Keep the existing image until its replacement has been committed."""
import logging
import re
import shutil
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from app.models.model_galerie import GaleriePhoto
from app.models.model_enterprise import Enterprise
from app.models.model_produit import Produit
from app.models.model_user import User, SubUser


_references = {
    "produits": (Produit.image_url, GaleriePhoto.image_url),
    "galerie": (GaleriePhoto.image_url, Produit.image_url),
    "avatars": (User.avatar_url, SubUser.avatar_url),
    "logos": (User.logo_entreprise, Enterprise.logo_url),
}


def commit_image(db, record, folder, upload=None, *, attribute="image_url", delete=False):
    """Commit pending changes and the file reference together, never overwrite a shared file."""
    references = _references[folder]
    previous = getattr(record, attribute)
    directory = Path("upload") / folder
    new_url = None
    created = None
    try:
        if upload is not None:
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif"}:
                raise HTTPException(400, "Format d’image non pris en charge")
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / (uuid4().hex + suffix)
            with path.open("xb") as output:
                created = path
                shutil.copyfileobj(upload.file, output)
            new_url = f"/static/{folder}/{path.name}"
        if delete:
            db.delete(record)
        else:
            setattr(record, attribute, new_url)
        db.flush()
        db.commit()
    except Exception as exc:
        db.rollback()
        # En cas de perte de connexion pendant le commit, son résultat est incertain.
        if created and not getattr(exc, "connection_invalidated", False):
            created.unlink(missing_ok=True)
        raise

    # Une annexe peut encore utiliser la photo du produit d'origine.
    match = re.fullmatch(rf"/static/{folder}/([a-zA-Z0-9_-]+(?:[.][a-zA-Z0-9_-]+)+)", previous or "")
    if match:
        try:
            if not any(db.query(col).filter(col.endswith(previous, autoescape=True)).first()
                       for col in references):
                (directory / match[1]).unlink(missing_ok=True)
        except (OSError, SQLAlchemyError):
            logging.getLogger(__name__).warning("Nettoyage de l’ancienne image différé.")
    return new_url
