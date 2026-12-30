"""Transitions partagées entre paiement et modification de facture, sans commit."""
from datetime import datetime, timedelta

from app.models.model_clientfollowup import ClientFollowup, FollowupStatus
from app.models.model_commande import CommandeAchat, CommandeVente
from app.models.model_facture import TypeFacture
from app.models.model_unite_produit import UniteProduit


def reopen_order(db, invoice):
    if invoice.type == TypeFacture.achat and invoice.commande_achat_id:
        purchase = db.query(CommandeAchat).filter(
            CommandeAchat.id == invoice.commande_achat_id,
            CommandeAchat.enterprise_id == invoice.enterprise_id,
        ).with_for_update().first()
        if purchase and purchase.statut == "validée":
            purchase.statut = "en_attente"
        return
    if invoice.type != TypeFacture.vente or not invoice.commande_id:
        return
    sale = db.query(CommandeVente).filter(
        CommandeVente.id == invoice.commande_id,
        CommandeVente.enterprise_id == invoice.enterprise_id,
    ).with_for_update().first()
    if not sale or sale.statut == "annulée":
        return
    sale.statut = "en_attente"
    followup = db.query(ClientFollowup).filter(
        ClientFollowup.commande_id == sale.id,
        ClientFollowup.enterprise_id == invoice.enterprise_id,
        ClientFollowup.type_followup == "fidélisation",
    ).first()
    if followup:
        followup.type_followup = "relance_paiement"
        followup.statut = FollowupStatus.en_attente
        followup.payment_reminder_enabled = True
        followup.date_prochain_envoi = datetime.utcnow() + timedelta(
            days=followup.delai_avant_relance or 2
        )
    # La vente reste ouverte : ne jamais rendre les unités disponibles.
    for unit in db.query(UniteProduit).filter(
        UniteProduit.commande_vente_id == sale.id,
        UniteProduit.enterprise_id == invoice.enterprise_id,
        UniteProduit.statut == "vendu",
    ).with_for_update().all():
        unit.statut = "en cours"
        unit.date_modification = datetime.utcnow()
