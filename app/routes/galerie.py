from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException
from sqlalchemy.orm import Session
from app.database import get_db
from app.models.model_galerie import GaleriePhoto
from app.models.model_produit import Produit
from app.services.enterprise_service import actor_enterprise_id, enterprise_scope_filter
from typing import List
from app.schemas.galerie_schema import GalerieOut
from app.services.media_transaction import commit_image
from datetime import datetime
from app.utils.permissions import check_role
from app.schemas.user_schema import RoleEnum


router = APIRouter(prefix="/galerie", tags=["Galerie Produit"])

@router.post("/", response_model=dict)
def ajouter_photo_galerie(
    produit_id: int = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock])),
):
    parent_user_id = (
        current_user.parent_user_id
        if not current_user.is_main_user
        else current_user.id
    )
    produit = db.query(Produit).filter(
        Produit.id == produit_id,
        enterprise_scope_filter(Produit, current_user),
        Produit.date_suppression.is_(None),
    ).first()
    if not produit:
        raise HTTPException(status_code=404, detail="Produit non trouvé")

    g = GaleriePhoto(
        produit_id=produit_id,
        enterprise_id=actor_enterprise_id(current_user),
        date_ajout=datetime.utcnow()
    )
    db.add(g)
    url = commit_image(db, g, "galerie", file)
    return {"message": "Image ajoutée à la galerie", "image_url": url}


@router.put("/{image_id}", response_model=dict)
def update_image_galerie(
    image_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock])),
):
    parent_user_id = current_user.parent_user_id if not current_user.is_main_user else current_user.id
    image = db.query(GaleriePhoto).join(GaleriePhoto.produit).filter(
        GaleriePhoto.id == image_id,
        enterprise_scope_filter(Produit, current_user),
    ).first()
    if not image:
        raise HTTPException(status_code=404, detail="Image non trouvée")

    url = commit_image(db, image, "galerie", file)
    return {"message": "Image mise à jour avec succès", "image_url": url}

@router.delete("/{image_id}", response_model=dict)
def delete_image_galerie(
    image_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock])),
):
    parent_user_id = current_user.parent_user_id if not current_user.is_main_user else current_user.id
    image = db.query(GaleriePhoto).join(GaleriePhoto.produit).filter(
        GaleriePhoto.id == image_id,
        enterprise_scope_filter(Produit, current_user),
    ).first()
    if not image:
        raise HTTPException(status_code=404, detail="Image non trouvée")

    commit_image(db, image, "galerie", delete=True)

    return {"message": "Image supprimée avec succès"}



@router.get("/{produit_id}", response_model=List[GalerieOut])
def get_galerie_by_produit(
    produit_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([
        RoleEnum.admin,
        RoleEnum.gestionnaire_stock,
        RoleEnum.technicien,
        RoleEnum.caissier,
        RoleEnum.commercial,
    ])),
):
    parent_user_id = current_user.parent_user_id if not current_user.is_main_user else current_user.id
    images = db.query(GaleriePhoto).join(GaleriePhoto.produit).filter(
        GaleriePhoto.produit_id == produit_id,
        enterprise_scope_filter(Produit, current_user),
    ).order_by(GaleriePhoto.date_ajout.desc()).all()
    return images
