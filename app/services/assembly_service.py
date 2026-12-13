"""Unit-specific stock assembly, serialized with the existing product locks."""
from datetime import datetime

from fastapi import HTTPException
from app.models.model_assembly import Assembly, AssemblyUnit
from app.models.model_produit import Produit
from app.models.model_unite_produit import UniteProduit
from app.services.unit_reassignment_service import count_available_units
from app.utils.i18n import user_text


def ensure_product_not_assembled(db, product_id, enterprise_id, actor=None):
    if db.query(Assembly.id).join(AssemblyUnit, AssemblyUnit.assembly_id == Assembly.id).filter(
        Assembly.enterprise_id == enterprise_id, Assembly.status == "validated",
        AssemblyUnit.product_id == product_id).first():
        raise HTTPException(409, user_text(actor, "Ce produit appartient à un assemblage actif. Annulez cet assemblage avant cette opération.", "This product belongs to an active assembly. Cancel the assembly before this operation."))


def ensure_units_transferable(db, unit_ids, enterprise_id, actor=None):
    if db.query(Assembly.id).filter(Assembly.enterprise_id == enterprise_id,
        Assembly.status == "validated", Assembly.target_unit_id.in_(unit_ids)).first():
        raise HTTPException(409, user_text(actor, "Cette machine appartient à un assemblage actif. Annulez l’assemblage avant de la retirer ou de la transférer.", "This machine belongs to an active assembly. Cancel the assembly before removing or transferring it."))


def transition(db, row, actor, cancel=False):
    from app.utils.logger import log_action
    desired = "cancelled" if cancel else "validated"
    if row.status == desired:
        return  # retry-safe
    if row.status != ("validated" if cancel else "draft"):
        raise HTTPException(409, user_text(actor, "Transition d’assemblage impossible", "This assembly status change is not allowed"))
    ids = [row.target_unit_id, *row.component_unit_ids]
    product_ids = [p for (p,) in db.query(UniteProduit.produit_id).filter(UniteProduit.id.in_(ids)).all() if p]
    products = db.query(Produit).filter(Produit.id.in_(product_ids)).order_by(Produit.id).with_for_update().all()
    units = db.query(UniteProduit).filter(UniteProduit.id.in_(ids)).order_by(UniteProduit.id).with_for_update().populate_existing().all()
    by_id = {u.id: u for u in units}
    if len(units) != len(ids) or any(u.enterprise_id != row.enterprise_id for u in units):
        raise HTTPException(409, user_text(actor, "Une unité a été supprimée ou déplacée ; recréez le brouillon", "A unit was removed or moved; create a new draft"))
    if any(p.date_suppression is not None for p in products):
        raise HTTPException(409, user_text(actor, "Une fiche produit a été supprimée", "A product record was deleted"))
    target = by_id[row.target_unit_id]
    if (target.statut or "").strip().lower() != "disponible" or target.commande_vente_id:
        raise HTTPException(409, user_text(actor, "La machine cible doit être disponible, ni vendue ni en cours", "The target machine must be available, not sold or reserved"))
    expected = "integre" if cancel else "disponible"
    components = [by_id[i] for i in row.component_unit_ids]
    if any((u.statut or "").strip().lower() != expected or u.commande_vente_id for u in components):
        raise HTTPException(409, user_text(actor, "Un composant n’est plus disponible pour cette opération", "A component is no longer available for this operation"))
    # No nested assemblies: keeps ownership and reversal unambiguous.
    if not cancel and db.query(Assembly.id).filter(Assembly.enterprise_id == row.enterprise_id,
        Assembly.status == "validated", Assembly.target_unit_id.in_(row.component_unit_ids)).first():
        raise HTTPException(409, user_text(actor, "Une machine déjà assemblée ne peut pas être utilisée comme composant", "An assembled machine cannot be used as a component"))
    snapshot_units = [row.snapshot["target"], *row.snapshot["components"]]
    if any(by_id[s["unit_id"]].produit_id != s["product_id"] for s in snapshot_units):
        raise HTTPException(409, user_text(actor, "Une unité a changé de fiche ; recréez le brouillon", "A unit was reassigned to another product; create a new draft"))
    now = datetime.utcnow()
    for unit in components:
        unit.statut = "disponible" if cancel else "integre"
        unit.date_modification = now
    row.status = desired
    if cancel:
        row.cancelled_at = now
    else:
        row.validated_at = now
    db.flush()
    for product in products:
        product.quantite = count_available_units(db, product.id, row.enterprise_id)
        product.date_modification = now
    log_action(db, user_text(actor, "Assemblage annulé", "Assembly cancelled") if cancel else user_text(actor, "Assemblage validé", "Assembly validated"), "assemblage", row.id,
        actor, details=f"~ {row.snapshot['target']['code']} ← " + ", ".join(s['code'] for s in row.snapshot['components']), commit=False)
