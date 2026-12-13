"""Enterprise-scoped assemblies: drafts, indexed unit lookup and stock transitions."""
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, ValidationError, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import and_, or_, func
import re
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
from app.utils.i18n import user_text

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
            raise PydanticCustomError("distinct_component_units", "Les unités composantes doivent être uniques et valides")
        if self.target_unit_id in ids:
            raise PydanticCustomError("self_component", "Une unité ne peut pas être son propre composant")
        return self


def draft_payload(raw: dict = Body(...), actor=Depends(access)):
    try:
        return AssemblyDraftCreate.model_validate(raw)
    except ValidationError as error:
        code = error.errors()[0]["type"]
        messages = {
            "distinct_component_units": ("Les unités composantes doivent être uniques et valides", "Component units must be unique and valid"),
            "self_component": ("Une unité ne peut pas être son propre composant", "A unit cannot be its own component"),
        }
        french, english = messages.get(code, ("Vérifiez la machine cible, les composants et la note du brouillon", "Check the target machine, components and draft note"))
        raise HTTPException(422, user_text(actor, french, english))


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
def create_draft(payload: AssemblyDraftCreate = Depends(draft_payload), db: Session = Depends(get_db), actor=Depends(access)):
    enterprise_id = actor_enterprise_id(actor)
    try:
        _require_commerce(db, enterprise_id)
    except HTTPException as error:
        if error.status_code == 404:
            raise HTTPException(404, user_text(actor, "Entreprise introuvable", "Company not found"))
        raise HTTPException(error.status_code, user_text(actor, "Les assemblages sont réservés aux entreprises Commerce", "Assemblies are available only for commerce businesses"))
    ids = [payload.target_unit_id, *payload.component_unit_ids]
    units = db.query(UniteProduit).options(joinedload(UniteProduit.produit)).filter(
        UniteProduit.enterprise_id == enterprise_id, UniteProduit.id.in_(ids),
    ).all()
    if len(units) != len(ids):
        raise HTTPException(404, user_text(actor, "Une unité est introuvable dans cette entreprise", "A unit could not be found in this company"))
    if any((u.statut or "").strip().lower() != "disponible" or u.commande_vente_id is not None or not u.produit or u.produit.date_suppression is not None for u in units):
        raise HTTPException(409, user_text(actor, "Toutes les unités doivent appartenir à des produits actifs et être disponibles", "All units must belong to active products and be available"))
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
    log_action(db, user_text(actor, "Brouillon d’assemblage créé", "Assembly draft created"), "assemblage", row.id, actor,
        details=user_text(actor, "Brouillon uniquement : aucun mouvement de stock", "Draft only: no stock movement"), commit=False)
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
    limit: int = Query(30, ge=1, le=100), db: Session = Depends(get_db), actor=Depends(access),
    excluded_ids: str = ""):
    query = db.query(UniteProduit).join(Produit).options(joinedload(UniteProduit.produit)).filter(
        UniteProduit.enterprise_id == actor_enterprise_id(actor), Produit.enterprise_id == actor_enterprise_id(actor), Produit.date_suppression.is_(None),
        func.lower(func.trim(UniteProduit.statut)) == "disponible", UniteProduit.commande_vente_id.is_(None))
    if excluded_ids:
        try:
            excluded = [int(value) for value in excluded_ids.split(",")]
            if len(excluded) > 101 or any(value <= 0 for value in excluded):
                raise ValueError()
        except ValueError:
            raise HTTPException(422, user_text(actor, "Liste d’unités exclues invalide", "Invalid excluded-unit list"))
        query = query.filter(UniteProduit.id.notin_(excluded))
    if search.strip():
        from app.routes.produit import _product_search_variants, _normalized_sql_text, _initials_match
        compact, acronym, _, normalized = _product_search_variants(search)
        if not compact:
            raise HTTPException(422, user_text(actor, "Recherche invalide", "Invalid search"))
        fields = (Produit.nom, Produit.caracteristiques, Produit.couleur, Produit.commentaire,
            UniteProduit.code_barre, UniteProduit.tracabilite)
        postgres = db.get_bind().dialect.name == "postgresql"
        def normalize(field):
            if postgres:
                return _normalized_sql_text(field)
            value = func.lower(func.coalesce(field, ""))
            for separator in (" ", "-", "_", ".", "/", "\t", "\n"):
                value = func.replace(value, separator, "")
            return value
        # Each term can match any searchable field; order and spacing do not
        # matter. Apply this to the entire enterprise BEFORE offset/limit.
        tokens = list(dict.fromkeys(re.findall(r"[a-z]+|[0-9]+", normalized)))
        matches = [and_(*(or_(*(normalize(field).like(f"%{token}%") for field in fields)) for token in tokens))]
        if postgres and len(tokens) > 1 and acronym:
            matches.extend(_initials_match(field, acronym) for field in fields)
        query = query.filter(or_(*matches))
    return [{"unit_id": u.id, "product_id": u.produit_id, "product_name": u.produit.nom,
        "code": u.code_barre or u.tracabilite} for u in query.order_by(Produit.nom, UniteProduit.id).offset(offset).limit(limit).all()]


@router.get("/{assembly_id}")
def detail(assembly_id: int, db: Session = Depends(get_db), actor=Depends(read_access)):
    row = db.query(Assembly).filter(Assembly.id == assembly_id,
        Assembly.enterprise_id == actor_enterprise_id(actor)).first()
    if not row:
        raise HTTPException(404, user_text(actor, "Assemblage introuvable", "Assembly not found"))
    return serialize(row, actor)


@router.post("/{assembly_id}/validate")
def validate(assembly_id: int, db: Session = Depends(get_db), actor=Depends(access)):
    return _transition(assembly_id, db, actor, False)


@router.post("/{assembly_id}/cancel")
def cancel(assembly_id: int, db: Session = Depends(get_db), actor=Depends(access)):
    return _transition(assembly_id, db, actor, True)


@router.delete("/{assembly_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_draft(assembly_id: int, db: Session = Depends(get_db), actor=Depends(access)):
    row = db.query(Assembly).filter(Assembly.id == assembly_id,
        Assembly.enterprise_id == actor_enterprise_id(actor)).with_for_update().first()
    if not row:
        raise HTTPException(404, user_text(actor, "Brouillon introuvable", "Draft not found"))
    if row.status != "draft":
        raise HTTPException(409, user_text(actor, "Seul un brouillon peut être supprimé. Un assemblage validé doit être annulé pour restituer les composants.", "Only drafts can be deleted. Cancel a validated assembly to restore the components."))
    db.query(AssemblyUnit).filter(AssemblyUnit.assembly_id == row.id).delete(synchronize_session=False)
    db.delete(row)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _transition(assembly_id, db, actor, cancel):
    try:
        row = db.query(Assembly).filter(Assembly.id == assembly_id,
            Assembly.enterprise_id == actor_enterprise_id(actor)).with_for_update().first()
        if not row:
            raise HTTPException(404, user_text(actor, "Assemblage introuvable", "Assembly not found"))
        transition(db, row, actor, cancel)
        db.commit()
        db.refresh(row)
        return serialize(row, actor)
    except Exception:
        db.rollback()
        raise
