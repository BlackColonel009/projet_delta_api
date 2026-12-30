"""A source limits a spend; it is never booked as a second flow."""
from fastapi import HTTPException
from sqlalchemy import and_, func

from app.models.model_client import Client
from app.models.model_depense import Depense, CashEnvelope
from app.models.model_facture import Facture, TypeFacture
from app.models.model_paiement import Paiement
from app.services.enterprise_service import actor_enterprise_id, enterprise_scope_filter
from app.services.invoice_adjustments import money
from app.utils.i18n import user_text


def receipts(db, actor):
    return db.query(Paiement).join(Facture, Facture.id == Paiement.facture_id).filter(
        enterprise_scope_filter(Paiement, actor), enterprise_scope_filter(Facture, actor),
        Facture.type == TypeFacture.vente, Paiement.montant > 0,
        func.lower(func.trim(Facture.statut)).notin_(
            ["annulée","annulee","annulé","annule","cancelled","canceled","brouillon","devis","proforma"]))


def allocate(db, actor, data):
    eid = actor_enterprise_id(actor)
    new = data.envelope_amount is not None or data.envelope_name is not None
    if sum((bool(data.payment_id), bool(data.envelope_id), new)) > 1:
        raise HTTPException(422, "Une seule provenance est autorisée.")
    if data.payment_id:
        source = receipts(db, actor).filter(Paiement.id == data.payment_id).with_for_update().first()
        column = Depense.payment_id
    elif data.envelope_id:
        source = db.query(CashEnvelope).filter(CashEnvelope.id == data.envelope_id,
            CashEnvelope.enterprise_id == eid).with_for_update().first()
        column = Depense.envelope_id
    elif new:
        name = (data.envelope_name or "").strip()
        if not name or not data.envelope_amount or money(data.envelope_amount) < data.montant:
            raise HTTPException(422, user_text(actor,"Vérifiez le nom et le montant de l’enveloppe.",
                                              "Check the envelope name and amount."))
        source = CashEnvelope(enterprise_id=eid, name=name, amount=money(data.envelope_amount))
        db.add(source)
        db.flush()
        return source.id
    else:
        return None
    if not source:
        raise HTTPException(404, user_text(actor,"Source introuvable.", "Funding source not found."))
    # Recompute after locking the source: concurrent expenses share the same limit.
    spent = db.query(func.sum(Depense.montant)).filter(column == source.id).scalar()
    remaining = money(source.montant if data.payment_id else source.amount) - money(spent)
    if money(data.montant) > remaining:
        raise HTTPException(409, user_text(actor,"Solde disponible insuffisant : ", "Available balance: ")+str(remaining))
    return data.envelope_id


def sources(db, actor, start, end):
    def grouped(key):
        return db.query(key.label("source"),func.sum(Depense.montant).label("spent")).filter(
            enterprise_scope_filter(Depense,actor), key.isnot(None)).group_by(key).subquery()

    paid = grouped(Depense.payment_id)
    payments = receipts(db,actor).outerjoin(Client,and_(Client.id == Facture.client_id,
        enterprise_scope_filter(Client,actor))).outerjoin(paid,paid.c.source == Paiement.id).filter(
        Paiement.date_paiement.between(start,end)).with_entities(
        Paiement.id,Paiement.facture_id,Client.nom,Paiement.montant,paid.c.spent
    ).order_by(Paiement.date_paiement.desc(),Paiement.id.desc())
    used = grouped(Depense.envelope_id)
    envelopes = db.query(CashEnvelope.id,CashEnvelope.name,CashEnvelope.amount,used.c.spent).outerjoin(
        used,used.c.source == CashEnvelope.id).filter(
        CashEnvelope.enterprise_id==actor_enterprise_id(actor)).order_by(CashEnvelope.id.desc())

    def entry(key, label, amount, spent):
        return dict(id=key,label=label,amount=money(amount),spent=money(spent),
                    remaining=money(amount)-money(spent))

    return {"payments":[entry(pid,f"F{fid} · P{pid} · {name or '-'}",amount,spent)
                        for pid,fid,name,amount,spent in payments],
            "envelopes":[entry(i,f"{name} · E{i}",amount,spent) for i,name,amount,spent in envelopes]}
