from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.model_fournisseur import Fournisseur
from app.models.model_purchase_note import PurchaseNote
from app.models.model_produit import Produit
from app.models.model_user import User
from app.schemas.purchase_note_schema import PurchaseNoteCreate, PurchaseNoteOut, PurchaseNoteStockLink
from app.schemas.user_schema import RoleEnum
from app.services.enterprise_service import actor_enterprise_id, actor_owner_id, enterprise_scope_filter
from app.utils.permissions import check_role

router = APIRouter(prefix="/purchase-notes", tags=["Purchase notes"])


def _require_main_user(actor):
    if not isinstance(actor, User) or not actor.is_main_user:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cette fonction est réservée au compte principal.")


@router.get("/", response_model=list[PurchaseNoteOut])
def list_purchase_notes(
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    actor=Depends(check_role([RoleEnum.admin])),
):
    _require_main_user(actor)
    return (
        db.query(PurchaseNote)
        .filter(enterprise_scope_filter(PurchaseNote, actor))
        .order_by(PurchaseNote.ordered_at.desc(), PurchaseNote.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )


@router.post("/", response_model=PurchaseNoteOut, status_code=status.HTTP_201_CREATED)
def create_purchase_note(
    data: PurchaseNoteCreate,
    db: Session = Depends(get_db),
    actor=Depends(check_role([RoleEnum.admin])),
):
    _require_main_user(actor)
    supplier_name = data.supplier_name.strip() if data.supplier_name else None
    if data.supplier_id is not None:
        supplier = db.query(Fournisseur).filter(
            Fournisseur.id == data.supplier_id,
            enterprise_scope_filter(Fournisseur, actor),
        ).first()
        if supplier is None:
            raise HTTPException(status_code=404, detail="Fournisseur introuvable dans cette entreprise.")
        supplier_name = supplier.nom
    note = PurchaseNote(
        user_id=actor_owner_id(actor),
        enterprise_id=actor_enterprise_id(actor),
        supplier_id=data.supplier_id,
        supplier_name=supplier_name,
        product_name=data.product_name,
        quantity=data.quantity,
        characteristics=data.characteristics,
        comment=data.comment,
        supplier_address=data.supplier_address,
        ordered_at=data.ordered_at,
    )
    db.add(note)
    db.commit()
    db.refresh(note)
    return note


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_purchase_note(
    note_id: int,
    db: Session = Depends(get_db),
    actor=Depends(check_role([RoleEnum.admin])),
):
    _require_main_user(actor)
    note = db.query(PurchaseNote).filter(
        PurchaseNote.id == note_id,
        enterprise_scope_filter(PurchaseNote, actor),
    ).first()
    if note is None:
        raise HTTPException(status_code=404, detail="Note d'achat introuvable.")
    if note.stock_product_id is not None:
        raise HTTPException(status_code=409, detail="Cette note a déjà créé un produit en stock et ne peut plus être supprimée.")
    db.delete(note)
    db.commit()


@router.post("/{note_id}/stock-link", response_model=PurchaseNoteOut)
def link_purchase_note_to_stock(
    note_id: int,
    data: PurchaseNoteStockLink,
    db: Session = Depends(get_db),
    actor=Depends(check_role([RoleEnum.admin])),
):
    _require_main_user(actor)
    note = db.query(PurchaseNote).filter(
        PurchaseNote.id == note_id,
        enterprise_scope_filter(PurchaseNote, actor),
    ).with_for_update().first()
    if note is None:
        raise HTTPException(status_code=404, detail="Note d'achat introuvable.")
    if note.stock_product_id is not None:
        raise HTTPException(status_code=409, detail="Cette note a déjà été ajoutée au stock.")
    product = db.query(Produit).filter(
        Produit.id == data.product_id,
        enterprise_scope_filter(Produit, actor),
    ).first()
    if product is None:
        raise HTTPException(status_code=404, detail="Produit introuvable dans cette entreprise.")
    note.stock_product_id = product.id
    note.stock_added_at = datetime.utcnow()
    db.commit()
    db.refresh(note)
    return note
