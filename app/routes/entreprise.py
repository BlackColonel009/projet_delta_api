from datetime import date
from app.services.admin_reports import AdminReports
from app.utils.permissions import check_role
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.database import get_db
from app.models.model_user import SubUser, User
from app.models.model_produit import Produit
from app.models.model_commande import CommandeVente
from app.models.model_enterprise import EnterpriseMembership

router = APIRouter(prefix="/entreprise", tags=["Entreprise"])

# 🏢 Infos basiques sur l'entreprise
@router.get("/info")
def get_entreprise_info(
    db: Session = Depends(get_db),
    current_user=Depends(check_role([])),
    date_debut: date | None = None,
    date_fin: date | None = None,
):
    if not current_user.is_main_user:
        raise HTTPException(403, "Compte principal requis")
    return AdminReports(db, current_user, date_debut, date_fin).summary()


# 📊 Infos complètes sur l’entreprise
@router.get("/info/complete")
def get_entreprise_info_complete(
    db: Session = Depends(get_db),
    current_user=Depends(check_role([])),
):
    if not current_user.is_main_user:
        raise HTTPException(403, "Compte principal requis")
    reports = AdminReports(db, current_user)
    summary = reports.summary()
    users = [{"id": current_user.id, "email": current_user.email, "username": current_user.username,
              "role": "admin", "is_main_user": True}]
    for member in db.query(SubUser).join(
        EnterpriseMembership, EnterpriseMembership.sub_user_id == SubUser.id
    ).filter(reports.members, SubUser.parent_user_id == current_user.id):
        users.append({"id": member.id, "email": None, "username": member.username,
                      "role": member.role, "is_main_user": False})
    products = db.query(Produit).filter(
        Produit.enterprise_id == reports.eid, Produit.date_suppression.is_(None)
    ).order_by(Produit.date_creation.desc()).limit(10)
    sales = db.query(CommandeVente).filter(
        CommandeVente.enterprise_id == reports.eid, CommandeVente.statut.in_(["validée", "en_attente"])
    ).order_by(CommandeVente.date_commande.desc()).limit(10)
    return {
        "societe": summary["societe"], "total_utilisateurs": len(users), "utilisateurs": users,
        "total_produits": summary["total_produits"],
        "produits_recents": [{"id": p.id, "nom": p.nom, "categorie": p.categorie_id,
                              "prix_vente": p.prix_vente, "quantite": p.quantite,
                              "date_creation": p.date_creation} for p in products],
        "dernieres_ventes": [{"id": v.id, "client": v.client.nom if v.client and
                              v.client.enterprise_id == reports.eid else None,
                              "total_ttc": v.total_ttc, "date_commande": v.date_commande} for v in sales],
        "chiffre_affaires": summary["sales"],
    }

