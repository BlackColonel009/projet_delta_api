# 📡 ROUTES POUR LA FACTURATION
# Fichier : app/routes/facture.py

from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from typing import List
from app.database import get_db
from app.models.model_clientfollowup import ClientFollowup
from app.models.model_client import Client
from app.models.model_fournisseur import Fournisseur
from app.models.model_commande import CommandeVente
from app.models.model_depot import Depot
from app.models.model_facture import Facture, LigneFacture, TypeFacture
from app.models.model_facture_depot import FactureDepot
from app.models.model_paiement import Paiement
from app.models.model_produit import Produit
from app.models.model_unite_produit import UniteProduit
from app.routes import depot
from app.schemas.facture_depot_schema import FactureDepotOut
from app.schemas.facture_schema import (
    FactureOut,
    FactureCreate,
    InvoiceCustomLineCreate,
    InvoiceLineDisplayUpdate,
    InvoiceOfficialDateUpdate,
    InvoiceAdjustmentUpdate,
)
from fastapi.responses import FileResponse
from app.utils.logger import log_action
from app.utils.security import get_current_user
from app.utils.permissions import check_role
from app.schemas.user_schema import RoleEnum
from sqlalchemy.orm import joinedload
from app.utils.subscription_guard import enforce_invoice_quota
from app.services.enterprise_service import (
    actor_enterprise_id,
    actor_owner_id,
    enterprise_scope_filter,
)
from app.services.invoice_snapshot_service import (
    invoice_snapshot_values,
    validate_official_invoice_date,
)
from app.services.invoice_line_snapshot_service import (
    invoice_line_characteristics,
    serialize_characteristics,
)
import os
from decimal import Decimal
from app.services.invoice_adjustments import invoice_rate, invoice_totals, money
from app.services.invoice_order_state import reopen_order
from app.services.unit_reassignment_service import count_available_units

router = APIRouter(prefix="/factures", tags=["Facturation"])


def _can_delete_unit_after_purchase_cancellation(status: str | None) -> bool:
    return (status or "").strip().lower() in ("disponible", "indisponible")


@router.patch("/{facture_id}/adjustments")
def update_invoice_adjustments(
    facture_id: int,
    payload: InvoiceAdjustmentUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([
        RoleEnum.admin, RoleEnum.directeur, RoleEnum.commercial,
        RoleEnum.caissier, RoleEnum.comptable,
    ])),
):
    facture = db.query(Facture).filter(
        Facture.id == facture_id, enterprise_scope_filter(Facture, current_user),
    ).with_for_update().first()
    if not facture:
        raise HTTPException(status_code=404, detail="Facture non trouvée")
    status = (facture.statut or '').strip().lower()
    if status in {'payée', 'payee', 'paye', 'payé', 'soldée', 'soldee', 'soldé', 'solde', 'clôturée', 'cloturee', 'clôturé', 'cloture', 'annulée', 'annulee', 'annulé', 'annule'}:
        raise HTTPException(status_code=409, detail="Une facture soldée, clôturée ou annulée ne peut pas être modifiée.")
    paid = money(sum(p.montant or 0 for p in facture.paiements))
    if money(facture.total_ttc) > 0 and paid >= money(facture.total_ttc):
        raise HTTPException(status_code=409, detail="Cette facture est déjà soldée.")
    old_subtotal = sum((money(line.total_ligne) for line in facture.lignes), Decimal(0))
    if abs(old_subtotal - money(facture.remise_ht) - money(facture.total_ht)) > Decimal('0.01'):
        raise HTTPException(status_code=409, detail="Les lignes et le total historique ne correspondent pas. Vérifiez la facture avant modification.")
    _, net, tax, total = invoice_totals(facture.lignes, payload.remise_ht, Decimal(str(payload.taux_tva)))
    if total <= paid:
        raise HTTPException(status_code=409, detail="Le nouveau total doit rester supérieur aux paiements déjà reçus.")
    previous = f"remise HT={facture.remise_ht or 0}, total TTC={facture.total_ttc}"
    facture.remise_ht = float(money(payload.remise_ht))
    facture.taux_tva_snapshot = payload.taux_tva
    facture.afficher_remise = payload.afficher_remise
    facture.total_ht = float(net)
    facture.total_ttc = float(total)
    facture.statut = 'partielle' if paid > 0 else facture.statut
    log_action(db=db, current_user=current_user, action="Modification remise et TVA",
               type_entite="facture", entite_id=facture.id,
               details=f"{previous} → remise HT={facture.remise_ht}, TVA={payload.taux_tva}%, total TTC={total}, ligne remise affichée={payload.afficher_remise}", commit=False)
    db.commit()
    return {"message": "Remise et TVA mises à jour", "total_ht": float(net),
            "total_ttc": float(total), "montant_tva": float(tax)}

# ➕ Créer une facture complète
@router.post("/", response_model=FactureOut)
def create_facture(
    data: FactureCreate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock, RoleEnum.commercial]))
):
    parent_user_id = actor_owner_id(current_user)
    enterprise_id = actor_enterprise_id(current_user)
    enforce_invoice_quota(db, current_user)
    if data.client_id is not None and not db.query(Client).filter(
        Client.id == data.client_id,
        enterprise_scope_filter(Client, current_user),
    ).first():
        raise HTTPException(status_code=404, detail="Client introuvable")
    if data.fournisseur_id is not None and not db.query(Fournisseur).filter(
        Fournisseur.id == data.fournisseur_id,
        enterprise_scope_filter(Fournisseur, current_user),
    ).first():
        raise HTTPException(status_code=404, detail="Fournisseur introuvable")

    product_ids = {line.produit_id for line in data.lignes}
    company_products = {
        product.id: product
        for product in db.query(Produit).filter(
            Produit.id.in_(product_ids),
            enterprise_scope_filter(Produit, current_user),
            Produit.date_suppression.is_(None),
        ).all()
    }
    if set(company_products) != product_ids:
        raise HTTPException(
            status_code=404,
            detail="Un ou plusieurs produits sont introuvables dans cette entreprise.",
        )

    total_ht = sum(l.quantite * l.prix_unitaire for l in data.lignes)
    total_ttc = total_ht * (1 + data.tva / 100)

    facture = Facture(
        type=data.type,
        client_id=data.client_id,
        fournisseur_id=data.fournisseur_id,
        remarques=data.remarques,
        tva=data.tva,
        total_ht=total_ht,
        total_ttc=total_ttc,
        user_id=parent_user_id,  # 🔐 Liaison sécurisée
        enterprise_id=enterprise_id,
        date_creation=validate_official_invoice_date(data.invoice_date),
        technical_created_at=datetime.utcnow(),
        **invoice_snapshot_values(db, current_user, enterprise_id),
        
    )

    db.add(facture)
    db.flush()  # Pour générer facture.id

    for ligne in data.lignes:
        ligne_facture = LigneFacture(
            facture_id=facture.id,
            produit_id=ligne.produit_id,
            description=ligne.description,
            caracteristiques_snapshot=serialize_characteristics(
                company_products[ligne.produit_id].caracteristiques
            ),
            quantite=ligne.quantite,
            prix_unitaire=ligne.prix_unitaire,
            cout_achat_unitaire=float(
                company_products[ligne.produit_id].prix_achat or 0
            ),
            total_ligne=ligne.quantite * ligne.prix_unitaire,
            enterprise_id=enterprise_id,
        )
        db.add(ligne_facture)

    db.commit()
    db.refresh(facture)
    return facture


@router.patch("/{facture_id}/lines/{line_id}/display", response_model=dict)
def update_invoice_line_display(
    facture_id: int,
    line_id: int,
    payload: InvoiceLineDisplayUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([
        RoleEnum.admin,
        RoleEnum.directeur,
        RoleEnum.gestionnaire_stock,
        RoleEnum.commercial,
        RoleEnum.caissier,
        RoleEnum.comptable,
    ])),
):
    """Edit only the text printed for one invoice line."""

    facture = db.query(Facture).filter(
        Facture.id == facture_id,
        enterprise_scope_filter(Facture, current_user),
    ).with_for_update().first()
    if not facture:
        raise HTTPException(status_code=404, detail="Facture non trouvée")

    line = db.query(LigneFacture).filter(
        LigneFacture.id == line_id,
        LigneFacture.facture_id == facture.id,
        LigneFacture.enterprise_id == facture.enterprise_id,
    ).first()
    if not line:
        raise HTTPException(status_code=404, detail="Ligne de facture introuvable")

    description = payload.description.strip()
    if not description:
        raise HTTPException(status_code=422, detail="La désignation est obligatoire")
    characteristics = {
        key.strip(): value.strip()
        for key, value in payload.caracteristiques.items()
        if key.strip()
    }
    if len(characteristics) > 30:
        raise HTTPException(
            status_code=422,
            detail="Une ligne ne peut pas contenir plus de 30 caractéristiques.",
        )

    line.description = description
    line.caracteristiques_snapshot = serialize_characteristics(characteristics)
    log_action(
        db,
        action="Modification d'une ligne de facture",
        type_entite="facture",
        entite_id=facture.id,
        current_user=current_user,
        details=(
            f"Ligne #{line.id} personnalisée pour la facture #{facture.id}; "
            "la fiche produit n'a pas été modifiée."
        ),
        commit=False,
    )
    db.commit()
    db.refresh(line)
    return {
        "message": "Ligne de facture mise à jour.",
        "line": {
            "id": line.id,
            "description": line.description,
            "caracteristiques": invoice_line_characteristics(line),
        },
    }


@router.post("/{facture_id}/lines/custom", response_model=dict)
def add_custom_invoice_line(
    facture_id: int,
    payload: InvoiceCustomLineCreate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([
        RoleEnum.admin,
        RoleEnum.directeur,
        RoleEnum.gestionnaire_stock,
        RoleEnum.commercial,
        RoleEnum.caissier,
        RoleEnum.comptable,
    ])),
):
    """Ajoute une ligne propre à la facture, sans créer de produit ni toucher au stock."""

    facture = db.query(Facture).filter(
        Facture.id == facture_id,
        enterprise_scope_filter(Facture, current_user),
    ).with_for_update().first()
    if not facture:
        raise HTTPException(status_code=404, detail="Facture non trouvée")
    if (facture.statut or "").strip().lower() == "annulée":
        raise HTTPException(
            status_code=409,
            detail="Une ligne ne peut pas être ajoutée à une facture annulée.",
        )

    rate = invoice_rate(facture)
    previous_subtotal = sum((money(item.total_ligne) for item in facture.lignes), Decimal(0))
    if abs(previous_subtotal - money(facture.remise_ht) - money(facture.total_ht)) > Decimal('0.01'):
        raise HTTPException(status_code=409, detail="Les lignes et le total historique ne correspondent pas.")

    description = payload.description.strip()
    if not description:
        raise HTTPException(status_code=422, detail="La désignation est obligatoire")

    unit = (payload.unite or "").strip()
    total_line = round(payload.quantite * payload.prix_unitaire, 2)
    line = LigneFacture(
        facture_id=facture.id,
        produit_id=None,
        description=description,
        caracteristiques_snapshot=serialize_characteristics(
            {"Unité": unit} if unit else {}
        ),
        quantite=payload.quantite,
        prix_unitaire=payload.prix_unitaire,
        cout_achat_unitaire=0,
        total_ligne=total_line,
        user_id=actor_owner_id(current_user),
        enterprise_id=facture.enterprise_id,
    )
    db.add(line)
    db.flush()
    db.expire(facture, ['lignes'])

    _, net, _, total = invoice_totals(facture.lignes, facture.remise_ht, rate)
    facture.total_ht = float(net)
    facture.total_ttc = float(total)
    facture.taux_tva_snapshot = float(rate)

    total_paid = float(sum(payment.montant or 0 for payment in facture.paiements))
    if total_paid > 0:
        facture.statut = (
            "payée" if total_paid + 0.01 >= facture.total_ttc else "partielle"
        )
        if facture.statut == "partielle":
            reopen_order(db, facture)

    log_action(
        db,
        action="Ajout d'une ligne libre à une facture",
        type_entite="facture",
        entite_id=facture.id,
        current_user=current_user,
        details=(
            f"Ligne libre #{line.id} ajoutée à la facture #{facture.id}; "
            "aucun produit ni stock n'a été modifié."
        ),
        commit=False,
    )
    db.commit()
    db.refresh(line)

    return {
        "message": "Ligne ajoutée à cette facture uniquement.",
        "line": {
            "id": line.id,
            "description": line.description,
            "quantite": line.quantite,
            "prix_unitaire": line.prix_unitaire,
            "total_ligne": line.total_ligne,
            "caracteristiques": invoice_line_characteristics(line),
            "produit": None,
            "unites": [],
        },
        "total_ht": facture.total_ht,
        "total_ttc": facture.total_ttc,
        "statut": facture.statut,
    }

#changer le type de la facture
@router.patch("/{facture_id}/type", response_model=dict)
def update_facture_type(
    facture_id: int,
    nouveau_type: TypeFacture,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([
        RoleEnum.admin, 
        RoleEnum.gestionnaire_stock
    ]))
):
    facture = db.query(Facture).filter(
        Facture.id == facture_id,
        enterprise_scope_filter(Facture, current_user),
    ).first()

    if not facture:
        raise HTTPException(status_code=404, detail="Facture non trouvée")

    ancien_type = facture.type
    facture.type = nouveau_type
    db.commit()

    return {
        "message": f"Type de la facture #{facture_id} mis à jour de '{ancien_type.value}' à '{nouveau_type.value}'"
    }


@router.patch("/{facture_id}/official-date", response_model=dict)
def update_facture_official_date(
    facture_id: int,
    payload: InvoiceOfficialDateUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([
        RoleEnum.admin,
        RoleEnum.directeur,
        RoleEnum.gestionnaire_stock,
        RoleEnum.commercial,
        RoleEnum.caissier,
        RoleEnum.comptable,
    ])),
):
    """Change the business date without altering the technical creation date."""
    facture = db.query(Facture).filter(
        Facture.id == facture_id,
        enterprise_scope_filter(Facture, current_user),
    ).first()
    if not facture:
        raise HTTPException(status_code=404, detail="Facture non trouvée")

    old_date = facture.date_creation
    new_date = validate_official_invoice_date(payload.invoice_date)
    facture.date_creation = new_date
    log_action(
        db=db,
        current_user=current_user,
        action="Date officielle de facture modifiée",
        type_entite="facture",
        entite_id=facture.id,
        details=(
            f"Date officielle : {old_date.isoformat() if old_date else 'inconnue'} "
            f"→ {new_date.isoformat()}"
        ),
        commit=False,
    )
    db.commit()
    db.refresh(facture)
    return {
        "message": "Date officielle mise à jour.",
        "invoice_date": facture.date_creation,
        "technical_created_at": facture.technical_created_at,
    }

# Liste légère destinée à l'écran Factures. La route historique `/factures/`
# reste disponible pour les anciens clients qui attendent toutes les lignes.
@router.get("/summaries", response_model=dict)
def list_facture_summaries(
    db: Session = Depends(get_db),
    current_user=Depends(check_role([
        RoleEnum.admin,
        RoleEnum.gestionnaire_stock,
        RoleEnum.commercial,
        RoleEnum.caissier,
    ])),
):
    payment_totals = (
        db.query(
            Paiement.facture_id.label("facture_id"),
            func.coalesce(func.sum(Paiement.montant), 0.0).label("total_paye"),
        )
        .group_by(Paiement.facture_id)
        .subquery()
    )

    rows = (
        db.query(Facture, payment_totals.c.total_paye)
        .options(
            joinedload(Facture.client),
            joinedload(Facture.fournisseur),
        )
        .outerjoin(payment_totals, payment_totals.c.facture_id == Facture.id)
        .filter(enterprise_scope_filter(Facture, current_user))
        .order_by(Facture.date_creation.desc(), Facture.id.desc())
        .all()
    )
    if not getattr(current_user, "is_main_user", False):
        rows = [
            (facture, total)
            for facture, total in rows
            if getattr(facture.type, "value", facture.type) != "achat"
        ]

    items = []
    for facture, total_paye in rows:
        items.append({
            "id": facture.id,
            "type": facture.type.value if facture.type else None,
            "date_creation": facture.date_creation,
            "statut": facture.statut,
            "total_ht": facture.total_ht,
            "total_ttc": facture.total_ttc,
            "total_paye": float(total_paye or 0.0),
            "tva": facture.tva,
            "client": (
                {"id": facture.client.id, "nom": facture.client.nom}
                if facture.client else None
            ),
            "fournisseur": (
                {"id": facture.fournisseur.id, "nom": facture.fournisseur.nom}
                if facture.fournisseur else None
            ),
        })

    return {"items": items, "total": len(items)}


# 🔍 Lire une facture avec ses lignes
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session, joinedload, selectinload


@router.get("/{facture_id}", response_model=FactureOut)
def get_facture(
    facture_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([
        RoleEnum.admin,
        RoleEnum.gestionnaire_stock,
        RoleEnum.commercial
    ]))
):
    parent_user_id = actor_owner_id(current_user)

    facture = db.query(Facture)\
        .options(
            joinedload(Facture.fournisseur),
            joinedload(Facture.client),
            joinedload(Facture.lignes)
                .joinedload(LigneFacture.produit)
                .joinedload(Produit.unites)
        )\
        .filter(
            Facture.id == facture_id,
            enterprise_scope_filter(Facture, current_user),
        )\
        .first()

    if not facture:
        raise HTTPException(status_code=404, detail="Facture non trouvée")
    if facture.type and facture.type.value == "achat" and not getattr(current_user, "is_main_user", False):
        raise HTTPException(status_code=404, detail="Facture non trouvée")

    # Récupérer toutes les unités liées à la commande vente (si facture liée)
    all_unites = []
    if facture.commande_id:
        all_unites = db.query(UniteProduit).filter(
            UniteProduit.commande_vente_id == facture.commande_id,
            UniteProduit.enterprise_id == facture.enterprise_id,
        ).order_by(UniteProduit.id).all()

    index_unites = 0
    lignes_data = []

    for ligne in facture.lignes:
        produit = ligne.produit
        quantite = ligne.quantite or 0

        # Une ligne libre est purement documentaire : elle ne doit jamais
        # décaler l'association des unités QR des véritables produits.
        if produit is None:
            unites_for_line = []
        else:
            unites_for_line = all_unites[index_unites : index_unites + quantite]
            index_unites += quantite

        lignes_data.append({
            "id": ligne.id,
            "description": ligne.description,
            "quantite": quantite,
            "prix_unitaire": ligne.prix_unitaire,
            "total_ligne": ligne.total_ligne,
            "caracteristiques": invoice_line_characteristics(ligne),
            "produit": {
                "id": produit.id,
                "nom": produit.nom,
                "caracteristiques": produit.caracteristiques or {}
            } if produit else None,
            "unites": [
                {
                    "id": u.id,
                    "produit_id": u.produit_id,
                    "tracabilite": u.tracabilite,
                    "code_barre": u.code_barre,
                    "statut": u.statut,
                    "date_creation": u.date_creation,
                    "date_modification": u.date_modification,
                }
                for u in unites_for_line
            ]
        })

    total_paye = sum(p.montant for p in facture.paiements)
    try:
        effective_rate = float(invoice_rate(facture))
    except HTTPException:
        effective_rate = None

    return {
        "id": facture.id,
        "type": facture.type,
        "client_id": facture.client_id,
        "client": facture.client,
        "fournisseur_id": facture.fournisseur_id,
        "fournisseur": facture.fournisseur,
        "date_creation": facture.date_creation,
        "statut": facture.statut,
        "remarques": facture.remarques,
        "total_ht": facture.total_ht,
        "remise_ht": facture.remise_ht or 0,
        "afficher_remise": facture.afficher_remise,
        "taux_tva_snapshot": effective_rate,
        "total_ttc": facture.total_ttc,
        "total_paye": total_paye,
        "tva": facture.tva,
        "lignes": lignes_data
    }


# 🔄 Mettre à jour le statut d'une facture
@router.patch("/{facture_id}/statut", response_model=dict)
def update_facture_statut(
    facture_id: int,
    statut: str,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock , RoleEnum.commercial]))
):
    parent_user_id = actor_owner_id(current_user)
    facture = db.query(Facture).filter(
        Facture.id == facture_id,
        enterprise_scope_filter(Facture, current_user),
    ).first()
    if not facture:
        raise HTTPException(status_code=404, detail="Facture non trouvée")
    facture.statut = statut
    db.commit()
    return {"message": f"Statut de la facture #{facture_id} mis à jour en '{statut}'"}

# 📋 Lister toutes les factures de l'utilisateur connecté
# 📋 Lister toutes les factures de l'utilisateur connecté avec total_paye
@router.get("/", response_model=List[FactureOut])
def list_factures(
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock, RoleEnum.commercial, RoleEnum.caissier]))
):
    parent_user_id = actor_owner_id(current_user)

    factures = db.query(Facture)\
        .options(
            joinedload(Facture.fournisseur),
            joinedload(Facture.client),
            joinedload(Facture.lignes).joinedload(LigneFacture.produit)
        )\
        .filter(enterprise_scope_filter(Facture, current_user)).all()
    if not getattr(current_user, "is_main_user", False):
        factures = [
            facture
            for facture in factures
            if getattr(facture.type, "value", facture.type) != "achat"
        ]

    result = []

    for f in factures:
        total_paye = sum(p.montant for p in f.paiements) if f.paiements else 0.0

        lignes_data = []
        for ligne in f.lignes:
            produit = ligne.produit
            lignes_data.append({
                "id": ligne.id,
                "description": ligne.description,
                "quantite": ligne.quantite,
                "prix_unitaire": ligne.prix_unitaire,
                "total_ligne": ligne.total_ligne,
                "caracteristiques": invoice_line_characteristics(ligne),
                "produit": {
                    "id": produit.id,
                    "nom": produit.nom,
                    "caracteristiques": produit.caracteristiques or {},
                } if produit else None
            })

        result.append(FactureOut(
            id=f.id,
            total_ttc=f.total_ttc,
            statut=f.statut,
            total_ht=f.total_ht,
            remise_ht=f.remise_ht or 0,
            taux_tva_snapshot=f.taux_tva_snapshot,
            afficher_remise=f.afficher_remise,
            tva=f.tva,
            type=f.type,
            client_id=f.client_id,
            fournisseur_id=f.fournisseur_id,
            date_creation=f.date_creation,
            remarques=f.remarques,
            total_paye=total_paye,
            client=f.client,
            fournisseur=f.fournisseur,
            lignes=lignes_data
        ))

    return result

#modification d'unité
@router.patch("/facture/{facture_id}/valider-unites")
def valider_unites_apres_paiement(
    facture_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.caissier])),
):
    facture = db.query(Facture).filter(
        Facture.id == facture_id,
        enterprise_scope_filter(Facture, current_user),
    ).with_for_update().first()
    if not facture or facture.statut != "payée":
        raise HTTPException(status_code=400, detail="Facture non payée")

    if facture.type != TypeFacture.vente or not facture.commande_id:
        raise HTTPException(409, "Cette facture n’est pas liée à une vente.")
    for unite in db.query(UniteProduit).filter(
        UniteProduit.commande_vente_id == facture.commande_id,
        UniteProduit.enterprise_id == facture.enterprise_id,
        UniteProduit.statut == "en cours",
    ).with_for_update().all():
        unite.statut = "vendu"
        unite.date_modification = datetime.utcnow()
    db.commit()
    return {"message": "Unités marquées comme vendues"}

#Annuler la facture et remettre les unités en place
@router.post("/{facture_id}/annuler", response_model=dict)
def annuler_facture(
    facture_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.caissier]))
):
    from app.models.model_commande import CommandeVente, CommandeAchat
    from app.models.model_unite_produit import UniteProduit

    parent_user_id = actor_owner_id(current_user)
    facture = db.query(Facture).filter(
        Facture.id == facture_id,
        enterprise_scope_filter(Facture, current_user),
    ).with_for_update().first()
    if not facture:
        raise HTTPException(status_code=404, detail="Facture non trouvée")

    if facture.statut == "annulée":
        raise HTTPException(status_code=400, detail="Cette facture a déjà été annulée")

    from app.models.model_depense import Depense
    if db.query(Depense.id).join(Paiement, Paiement.id == Depense.payment_id).filter(
        Paiement.facture_id == facture.id
    ).first():
        raise HTTPException(409, "Cette facture finance une dépense. Vérifiez la caisse avant de l’annuler.")
    facture.statut = "annulée"

    # 🧾 Traitement selon le type de facture
    if facture.type.value == "vente":
        commande = db.query(CommandeVente).filter(
            CommandeVente.id == facture.commande_id,
            CommandeVente.enterprise_id == facture.enterprise_id,
        ).first()
        if not commande:
            raise HTTPException(status_code=404, detail="Commande de vente non trouvée")

        commande.statut = "annulée"
        

        # ✅ Réinitialiser les unités à "disponible"
        unites = db.query(UniteProduit).filter(
            UniteProduit.commande_vente_id == commande.id,
            UniteProduit.enterprise_id == facture.enterprise_id,
            UniteProduit.statut.in_(["en cours", "vendu"])
        ).with_for_update().all()

        affected_product_ids = {unite.produit_id for unite in unites}
        for unite in unites:
            unite.statut = "disponible"
            unite.commande_vente_id = None
            unite.date_modification = datetime.utcnow()

        db.flush()
        for produit_id in sorted(affected_product_ids):
            produit = db.query(Produit).filter(
                Produit.id == produit_id,
                Produit.enterprise_id == facture.enterprise_id,
            ).with_for_update().first()
            if produit:
                produit.quantite = count_available_units(db, produit_id, facture.enterprise_id)

        # ----------------------------------------------
        # Suppression automatique des suivis liés à cette commande annulée
        suivis_a_supprimer = db.query(ClientFollowup).filter(
            ClientFollowup.commande_id == facture.commande_id,
            ClientFollowup.enterprise_id == facture.enterprise_id,
        ).all()

        for suivi in suivis_a_supprimer:
            db.delete(suivi)

        
        # ----------------------------------------------

    elif facture.type.value == "achat":
        commande = db.query(CommandeAchat).filter(
            CommandeAchat.id == facture.commande_achat_id,
            CommandeAchat.enterprise_id == facture.enterprise_id,
        ).first()
        if not commande:
            raise HTTPException(status_code=404, detail="Commande d'achat non trouvée")
        
        # Une annulation d'achat ne doit jamais effacer une unité vendue ou
        # déjà engagée dans une vente.
        unites = db.query(UniteProduit).filter(
            UniteProduit.commande_achat_id == commande.id,
            UniteProduit.enterprise_id == facture.enterprise_id,
        ).with_for_update().all()
        protected = [
            unite for unite in unites
            if not _can_delete_unit_after_purchase_cancellation(unite.statut)
        ]
        if protected:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=(
                    "Impossible d'annuler cet achat : certaines unités sont "
                    "vendues ou en cours de vente."
                ),
            )

        commande.statut = "annulée"
        affected_product_ids = {unite.produit_id for unite in unites}

        for unite in unites:
            db.delete(unite)

        db.flush()
        for produit_id in sorted(affected_product_ids):
            produit = db.query(Produit).filter(
                Produit.id == produit_id,
                Produit.enterprise_id == facture.enterprise_id,
            ).with_for_update().first()
            if produit:
                produit.quantite = count_available_units(db, produit_id, facture.enterprise_id)

    else:
        raise HTTPException(status_code=400, detail="Type de facture non pris en charge")
    
    # ❌ Supprimer les traces dans ClientProduit
    from app.models.model_client_produit import ClientProduit

    client_produits = db.query(ClientProduit).filter(
        ClientProduit.commande_id == facture.commande_id,
        ClientProduit.enterprise_id == facture.enterprise_id,
    ).all() if facture.type == TypeFacture.vente and facture.commande_id else []

    for cp in client_produits:
        cp.note = "rejeté"
        cp.date_modification = datetime.utcnow()

    db.flush()

    # 📝 Log global
    log_action(
        commit=False,
        db=db,
        current_user=current_user,
        action="Facture annulée",
        type_entite="facture",
        entite_id=facture.id,
        details=f"Facture #{facture.id} annulée (type : {facture.type.value})"
    )
    db.commit()

    return {"message": f"Facture #{facture_id} annulée avec succès."}

@router.post("/facture-rapide/{depot_id}", response_model=FactureDepotOut)
def create_quick_facture_from_depot(
    depot_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock]))
):
    owner_id = actor_owner_id(current_user)
    enterprise_id = actor_enterprise_id(current_user)
    depot = db.query(Depot).filter(
        Depot.id == depot_id,
        enterprise_scope_filter(Depot, current_user),
    ).first()
    if not depot:
        raise HTTPException(status_code=404, detail="Dépôt introuvable")

    if depot.statut != "retire":
        raise HTTPException(status_code=400, detail="Le dépôt n'est pas encore retiré.")

    existing_facture = db.query(FactureDepot).filter(
        FactureDepot.depot_id == depot_id,
        FactureDepot.enterprise_id == enterprise_id,
    ).first()
    if existing_facture:
        raise HTTPException(status_code=400, detail="Une facture existe déjà pour ce dépôt.")

    montant_ht = depot.prix_total or 0
    tva = 0  # tu peux adapter ici
    montant_ttc = montant_ht + tva

    facture = FactureDepot(
        depot_id=depot.id,
        client_id=depot.client_id,
        montant_ht=montant_ht,
        tva=tva,
        montant_ttc=montant_ttc,
        statut="en_attente",
        date_facture=datetime.utcnow(),
        user_id=owner_id,
        enterprise_id=enterprise_id,
        **invoice_snapshot_values(db, current_user, enterprise_id),
    )

    db.add(facture)
    depot.statut = "retire"
    db.commit()
    db.refresh(facture)

    return facture

@router.get("/by-depot/{depot_id}", response_model=FactureDepotOut)
def get_facture_by_depot(
    depot_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(
        check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock])
    ),
):
    enterprise_id = actor_enterprise_id(current_user)
    facture = db.query(FactureDepot).join(Depot).filter(
        FactureDepot.depot_id == depot_id,
        FactureDepot.enterprise_id == enterprise_id,
        Depot.enterprise_id == enterprise_id,
    ).first()
    if not facture:
        raise HTTPException(status_code=404, detail="Pas de facture pour ce dépôt")
    return facture
