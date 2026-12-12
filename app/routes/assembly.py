"""Enterprise-scoped assemblies: drafts, indexed unit lookup and stock transitions."""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import or_
from app.models.model_produit import Produit

from app.database import get_db
from app.models.model_assembly import Assembly, AssemblyUnit
from app.models.model_unite_produit import UniteProduit
from app.routes.stock_arrival import _require_commerce
from app.schemas.user_schema import RoleEnum
from app.services.enterprise_service import actor_enterprise_id
from app.utils.logger import log_action
from app.utils.permissions import All_required, check_role
from app.services.assembly_service import transition

router = APIRouter(prefix="/assemblies", tags=["Assemblages"])
access = check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock])
read_access = All_required()


class AssemblyDraftCreate(BaseModel):
    target_unit_id: int = Field(gt=0)
    component_unit_ids: list[int] = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def distinct_units(self):
        ids = self.component_unit_ids
        if any(value <= 0 for value in ids) or len(set(ids)) != len(ids):
            raise ValueError("Les unités composantes doivent être uniques et valides")
        if self.target_unit_id in ids:
            raise ValueError("Une unité ne peut pas être son propre composant")
        return self


def serialize(row, actor=None):
    return {
        "id": row.id, "status": row.status, "notes": row.notes,
        "target_unit_id": row.target_unit_id,
        "component_unit_ids": row.component_unit_ids,
        "snapshot": row.snapshot, "created_by_name": row.created_by_name,
        "created_at": row.created_at,
        "validated_at": row.validated_at, "cancelled_at": row.cancelled_at,
        "can_manage": bool(actor and (getattr(actor, "is_main_user", False) or getattr(actor, "is_superuser", False)
            or getattr(actor, "role", None) in (RoleEnum.admin, RoleEnum.gestionnaire_stock, RoleEnum.directeur))),
    }


@router.post("", status_code=201)
def create_draft(payload: AssemblyDraftCreate, db: Session = Depends(get_db), actor=Depends(access)):
    enterprise_id = actor_enterprise_id(actor)
    _require_commerce(db, enterprise_id)
    ids = [payload.target_unit_id, *payload.component_unit_ids]
    units = db.query(UniteProduit).options(joinedload(UniteProduit.produit)).filter(
        UniteProduit.enterprise_id == enterprise_id, UniteProduit.id.in_(ids),
    ).all()
    if len(units) != len(ids):
        raise HTTPException(404, "Une unité est introuvable dans cette entreprise")
    if any(u.statut != "disponible" or u.commande_vente_id is not None or not u.produit or u.produit.date_suppression is not None for u in units):
        raise HTTPException(409, "Toutes les unités doivent appartenir à des produits actifs et être disponibles")
    by_id = {u.id: {"unit_id": u.id, "product_id": u.produit_id,
        "product_name": u.produit.nom, "code": u.code_barre or u.tracabilite} for u in units}
    row = Assembly(enterprise_id=enterprise_id, target_unit_id=payload.target_unit_id,
        component_unit_ids=payload.component_unit_ids, status="draft", notes=payload.notes,
        created_by_name=getattr(actor, "username", None) or getattr(actor, "email", "Agent"),
        snapshot={"target": by_id[payload.target_unit_id],
            "components": [by_id[i] for i in payload.component_unit_ids]})
    db.add(row)
    db.flush()
    db.add_all([AssemblyUnit(assembly_id=row.id, unit_id=u.id, product_id=u.produit_id) for u in units])
    log_action(db, "Brouillon d’assemblage créé", "assemblage", row.id, actor,
        details="Brouillon uniquement : aucun mouvement de stock", commit=False)
    db.commit()
    db.refresh(row)
    return serialize(row, actor)


@router.get("")
def list_drafts(offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100), product_id: int | None = None,
    db: Session = Depends(get_db), actor=Depends(read_access)):
    query = db.query(Assembly).filter(
        Assembly.enterprise_id == actor_enterprise_id(actor)
    )
    if product_id is not None:
        query = query.filter(Assembly.id.in_(db.query(AssemblyUnit.assembly_id).filter(AssemblyUnit.product_id == product_id)))
    return [serialize(row, actor) for row in query.order_by(Assembly.id.desc()).offset(offset).limit(limit).all()]


@router.get("/units")
def search_units(search: str = Query("", max_length=120), offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100), db: Session = Depends(get_db), actor=Depends(access)):
    query = db.query(UniteProduit).join(Produit).options(joinedload(UniteProduit.produit)).filter(
        UniteProduit.enterprise_id == actor_enterprise_id(actor), Produit.date_suppression.is_(None),
        UniteProduit.statut == "disponible", UniteProduit.commande_vente_id.is_(None))
    if search.strip():
        pattern = "%" + search.strip().replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.filter(or_(Produit.nom.ilike(pattern, escape="\\"),
            UniteProduit.code_barre.ilike(pattern, escape="\\"), UniteProduit.tracabilite.ilike(pattern, escape="\\")))
    return [{"unit_id": u.id, "product_id": u.produit_id, "product_name": u.produit.nom,
        "code": u.code_barre or u.tracabilite} for u in query.order_by(Produit.nom, UniteProduit.id).offset(offset).limit(limit).all()]


@router.get("/{assembly_id}")
def detail(assembly_id: int, db: Session = Depends(get_db), actor=Depends(read_access)):
    row = db.query(Assembly).filter(Assembly.id == assembly_id,
        Assembly.enterprise_id == actor_enterprise_id(actor)).first()
    if not row:
        raise HTTPException(404, "Assemblage introuvable")
    return serialize(row, actor)


@router.post("/{assembly_id}/validate")
def validate(assembly_id: int, db: Session = Depends(get_db), actor=Depends(access)):
    return _transition(assembly_id, db, actor, False)


@router.post("/{assembly_id}/cancel")
def cancel(assembly_id: int, db: Session = Depends(get_db), actor=Depends(access)):
    return _transition(assembly_id, db, actor, True)


def _transition(assembly_id, db, actor, cancel):
    try:
        row = db.query(Assembly).filter(Assembly.id == assembly_id,
            Assembly.enterprise_id == actor_enterprise_id(actor)).with_for_update().first()
        if not row:
            raise HTTPException(404, "Assemblage introuvable")
        transition(db, row, actor, cancel)
        db.commit()
        db.refresh(row)
        return serialize(row, actor)
    except Exception:
        db.rollback()
        raise
