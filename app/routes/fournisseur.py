from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from typing import List, Optional
from sqlalchemy import func, or_
from app.database import get_db
from app.models.model_fournisseur import Fournisseur
from app.schemas.fournisseur_schema import FournisseurCreate, FournisseurOut
from app.utils.security import get_current_user
from app.utils.permissions import check_role
from app.schemas.user_schema import RoleEnum
from app.utils.logger import log_action
from app.services.enterprise_service import (
    actor_enterprise_id,
    actor_owner_id,
    enterprise_scope_filter,
)


router = APIRouter(prefix="/fournisseurs", tags=["Fournisseurs"])

# ➕ Créer un fournisseur
@router.post("/", response_model=FournisseurOut)
def create_fournisseur(
    data: FournisseurCreate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin,  RoleEnum.gestionnaire_stock]))
):
    parent_user_id = actor_owner_id(current_user)
    fournisseur = Fournisseur(
        **data.dict(),
        user_id=parent_user_id,
        enterprise_id=actor_enterprise_id(current_user),
    )
    db.add(fournisseur)
    db.flush()
    db.refresh(fournisseur)

    log_action(
        commit=False,
        db=db,
        current_user=current_user,
        action="Ajout fournisseur",
        type_entite="fournisseur",
        entite_id=fournisseur.id,
        details=f"Fournisseur ajouté : {fournisseur.nom} ({fournisseur.telephone})"
    )
    db.commit()

    
    return fournisseur

# 📋 Lister tous les fournisseurs
@router.get("/", response_model=List[FournisseurOut])
def list_fournisseurs(
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    search: Optional[str] = Query(None, min_length=1, max_length=120),
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.caissier,  RoleEnum.commercial, RoleEnum.gestionnaire_stock]))
):
    query = db.query(Fournisseur).filter(
        enterprise_scope_filter(Fournisseur, current_user)
    )
    if search:
        value = search.strip()
        term = f"%{value}%"
        phone_column = Fournisseur.telephone
        normalized_phone = value
        for separator in (" ", "+", "-", "(", ")", "."):
            phone_column = func.replace(phone_column, separator, "")
            normalized_phone = normalized_phone.replace(separator, "")
        query = query.filter(or_(
            Fournisseur.nom.ilike(term),
            Fournisseur.email.ilike(term),
            Fournisseur.telephone.ilike(term),
            phone_column.ilike(f"%{normalized_phone}%"),
        ))
    return query.order_by(Fournisseur.id.desc()).offset(offset).limit(limit).all()

# 🔍 Voir un fournisseur par ID
@router.get("/{fournisseur_id}", response_model=FournisseurOut)
def get_fournisseur(
    fournisseur_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.caissier,  RoleEnum.commercial, RoleEnum.gestionnaire_stock]))
):
    parent_user_id = actor_owner_id(current_user)
    fournisseur = db.query(Fournisseur).filter(
        Fournisseur.id == fournisseur_id,
        enterprise_scope_filter(Fournisseur, current_user),
    ).first()
    if not fournisseur:
        raise HTTPException(status_code=404, detail="Fournisseur non trouvé")
    return fournisseur

# 🔄 Modifier un fournisseur
@router.put("/{fournisseur_id}", response_model=FournisseurOut)
def update_fournisseur(
    fournisseur_id: int,
    data: FournisseurCreate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin,  RoleEnum.gestionnaire_stock]))
):
    parent_user_id = actor_owner_id(current_user)
    fournisseur = db.query(Fournisseur).filter(
        Fournisseur.id == fournisseur_id,
        enterprise_scope_filter(Fournisseur, current_user),
    ).first()
    if not fournisseur:
        raise HTTPException(status_code=404, detail="Fournisseur non trouvé")
    for key, value in data.dict().items():
        setattr(fournisseur, key, value)
    db.flush()
    db.refresh(fournisseur)

    log_action(
        commit=False,
        db=db,
        current_user=current_user,
        action="Modification fournisseur",
        type_entite="fournisseur",
        entite_id=fournisseur.id,
        details=f"Fournisseur modifié : {fournisseur.nom}"
    )
    db.commit()

    
    return fournisseur

# ❌ Supprimer un fournisseur
@router.delete("/{fournisseur_id}")
def delete_fournisseur(
    fournisseur_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin]))
):
    parent_user_id = actor_owner_id(current_user)
    fournisseur = db.query(Fournisseur).filter(
        Fournisseur.id == fournisseur_id,
        enterprise_scope_filter(Fournisseur, current_user),
    ).first()
    if not fournisseur:
        raise HTTPException(status_code=404, detail="Fournisseur non trouvé")
    db.delete(fournisseur)
    db.flush()

    log_action(
        commit=False,
        db=db,
        current_user=current_user,
        action="Suppression fournisseur",
        type_entite="fournisseur",
        entite_id=fournisseur.id,
        details=f"Fournisseur supprimé : {fournisseur.nom}"
    )
    db.commit()

    
    return {"message": "Fournisseur supprimé avec succès"}
