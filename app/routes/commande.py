# 📦 ROUTES POUR Commande Vente et Achat

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import func, literal, or_
from datetime import datetime, timedelta
from typing import Optional
from app.database import get_db
from app.models.model_categorie import Categorie
from app.models.model_client_produit import ClientProduit
from app.models.model_clientfollowup import ClientFollowup, FollowupStatus
from app.models.model_produit import Produit
from app.models.model_client import Client
from app.models.model_fournisseur import Fournisseur
from app.models.model_commande import CommandeVente, LigneCommandeVente, CommandeAchat, LigneCommandeAchat
from app.models.model_unite_produit import UniteProduit
from app.models.model_user import User
from app.services.generate_facture_from_commande import generate_facture_from_commande
from app.services.traceability_service import create_generated_unit
from app.services.unit_reassignment_service import (
    count_available_units,
    product_has_tracked_units,
    sellable_product_quantity,
)
from app.schemas.commande_schema import (
    CommandeAchatCreate,
    CommandeAchatOut,
    CommandeVenteCreate,
    CommandeVenteOut,
)
from app.utils.security import get_current_user
from app.utils.permissions import check_role
from app.schemas.user_schema import RoleEnum
from app.utils.logger import log_action
from app.utils.subscription_guard import (
    enforce_invoice_quota,
    resolve_subscription_access,
)
from app.services.enterprise_service import (
    actor_enterprise_id,
    actor_owner_id,
    enterprise_scope_filter,
)

router_ventes = APIRouter(prefix="/commandes-ventes", tags=["Commandes Ventes"])
router_achats = APIRouter(prefix="/commandes-achats", tags=["Commandes Achats"])


def _ensure_main_account(actor):
    if not isinstance(actor, User) or not actor.is_main_user:
        raise HTTPException(status_code=403, detail="Les achats sont réservés au compte principal.")


def _serialize_ligne_commande(ligne):
    """Conserve le nom historique même si la fiche produit a été supprimée."""
    produit = getattr(ligne, "produit", None)
    nom_produit = getattr(produit, "nom", None) or ligne.description
    return {
        "id": ligne.id,
        "produit_id": ligne.produit_id,
        "nom_produit": nom_produit or f"Produit #{ligne.produit_id}",
        "description": ligne.description,
        "quantite": ligne.quantite,
        "prix_unitaire": ligne.prix_unitaire,
        "total_ligne": ligne.total_ligne,
    }


def _serialize_commande_vente(commande, *, product_summary=None, include_lines=True):
    return {
        "id": commande.id,
        "client_id": commande.client_id,
        "date_commande": commande.date_commande,
        "total_ht": commande.total_ht,
        "total_ttc": commande.total_ttc,
        "tva": commande.tva,
        "tva_appliquee": commande.tva_appliquee,
        "statut": commande.statut,
        "lignes": (
            [_serialize_ligne_commande(ligne) for ligne in commande.lignes]
            if include_lines
            else []
        ),
        "product_summary": product_summary,
    }


def _serialize_commande_achat(commande, *, product_summary=None, include_lines=True):
    return {
        "id": commande.id,
        "fournisseur_id": commande.fournisseur_id,
        "date_commande": commande.date_commande,
        "total_ht": commande.total_ht,
        "total_ttc": commande.total_ttc,
        "tva": commande.tva,
        "tva_appliquee": commande.tva_appliquee,
        "statut": commande.statut,
        "lignes": (
            [_serialize_ligne_commande(ligne) for ligne in commande.lignes]
            if include_lines
            else []
        ),
        "product_summary": product_summary,
    }


def _sales_product_summaries(db: Session, order_ids: list[int]) -> dict[int, str]:
    if not order_ids:
        return {}
    label = func.concat(
        LigneCommandeVente.quantite,
        literal(" × "),
        func.coalesce(Produit.nom, LigneCommandeVente.description, literal("Produit")),
    )
    rows = (
        db.query(
            LigneCommandeVente.commande_id,
            func.string_agg(label, literal(" • ")),
        )
        .outerjoin(Produit, Produit.id == LigneCommandeVente.produit_id)
        .filter(LigneCommandeVente.commande_id.in_(order_ids))
        .group_by(LigneCommandeVente.commande_id)
        .all()
    )
    return {order_id: summary for order_id, summary in rows}


def _purchase_product_summaries(db: Session, order_ids: list[int]) -> dict[int, str]:
    if not order_ids:
        return {}
    label = func.concat(
        LigneCommandeAchat.quantite,
        literal(" × "),
        func.coalesce(Produit.nom, LigneCommandeAchat.description, literal("Produit")),
    )
    rows = (
        db.query(
            LigneCommandeAchat.commande_id,
            func.string_agg(label, literal(" • ")),
        )
        .outerjoin(Produit, Produit.id == LigneCommandeAchat.produit_id)
        .filter(LigneCommandeAchat.commande_id.in_(order_ids))
        .group_by(LigneCommandeAchat.commande_id)
        .all()
    )
    return {order_id: summary for order_id, summary in rows}

# ➕ Créer une commande vente
@router_ventes.post("/")
def create_commande_vente(
    data: CommandeVenteCreate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.caissier, RoleEnum.commercial, RoleEnum.gestionnaire_stock]))
):
    try:
        result = _prepare_sale(data, db, current_user)
        # Seule validation de la vente : stock, suivi, historique et facture.
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def _prepare_sale(data: CommandeVenteCreate, db: Session, current_user):
    # Détermine l'utilisateur principal (parent) s'il s'agit d'un sous-utilisateur
    parent_user_id = actor_owner_id(current_user)
    enterprise_id = actor_enterprise_id(current_user)
    enforce_invoice_quota(db, current_user)
    subscription_access = resolve_subscription_access(db, current_user)

    # Vérifie que le client existe et appartient à l'utilisateur
    client = db.query(Client).filter(
        Client.id == data.client_id,
        enterprise_scope_filter(Client, current_user),
    ).first()
    if not client:
        raise HTTPException(status_code=404, detail="Client non trouvé")

    # Crée la commande vente
    commande = CommandeVente(
        client_id=data.client_id,
        tva_appliquee=data.tva_appliquee,
        user_id=parent_user_id,
        enterprise_id=enterprise_id,
        statut = data.statut
    )
    db.add(commande)
    # L'ID est nécessaire pour rattacher les unités, mais la commande ne doit
    # être validée qu'après toutes les vérifications de stock.
    db.flush()
    db.refresh(commande)
    print("🧾 Statut reçu :", data.statut)


    total_ht = 0

    # Verrouillage dans un ordre stable pour les ventes simultanées.
    products = db.query(Produit).filter(
        Produit.id.in_({line.produit_id for line in data.lignes}),
        Produit.date_suppression.is_(None),
        enterprise_scope_filter(Produit, current_user),
    ).order_by(Produit.id)
    if data.statut == "en_attente":
        products = products.with_for_update(of=Produit)
    by_id = {p.id: p for p in products.all()}
    low_stock = {}
    for ligne_data in data.lignes:
        produit = by_id.get(ligne_data.produit_id)

        if not produit:
            raise HTTPException(status_code=404, detail=f"Produit introuvable pour l'ID {ligne_data.produit_id}")

        stock_available = sellable_product_quantity(db, produit, enterprise_id)
        if stock_available < ligne_data.quantite:
            raise HTTPException(status_code=400, detail=f"Stock insuffisant pour {produit.nom} Contactez vite votre fournisseur!")



        prix_utilise = ligne_data.prix_unitaire if ligne_data.prix_unitaire is not None else produit.prix_vente
        total_ligne = prix_utilise * ligne_data.quantite
        total_ht += total_ligne

        # Crée la ligne de commande
        ligne_commande = LigneCommandeVente(
            commande_id=commande.id,
            produit_id=produit.id,
            description=produit.nom,
            quantite=ligne_data.quantite,
            prix_unitaire=prix_utilise,
            cout_achat_unitaire=float(produit.prix_achat or 0),
            total_ligne=total_ligne,
            enterprise_id=enterprise_id,
        )
        db.add(ligne_commande)

        if data.statut == "en_attente":
            # Si des codes QR sont fournis, on les valide et on les marque comme vendus
            if ligne_data.codes:
                codes = list(dict.fromkeys(
                    code.strip() for code in ligne_data.codes if code and code.strip()
                ))
                if len(codes) != ligne_data.quantite:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Le nombre d'unités QR uniques doit correspondre "
                            "à la quantité vendue."
                        ),
                    )
                reserved = set()
                for code in codes:
                    unite = db.query(UniteProduit).filter(
                        or_(
                            func.trim(UniteProduit.tracabilite) == code,
                            func.trim(UniteProduit.code_barre) == code,
                        ),
                        UniteProduit.produit_id == produit.id,
                        UniteProduit.enterprise_id == enterprise_id,
                        func.lower(func.trim(func.coalesce(UniteProduit.statut, ""))) == "disponible"
                    ).with_for_update().first()
                    if not unite or unite.id in reserved:
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                f"L'unité {code} n'est plus disponible. "
                                "Elle est peut-être vendue, indisponible ou déjà en cours de vente."
                            ),
                        )
                    reserved.add(unite.id)
                    unite.statut = "en cours"
                    unite.commande_vente_id = commande.id
                    unite.date_modification = datetime.utcnow()

            # Si aucun code QR n’est fourni, affecte automatiquement les unités disponibles
            else:
                # Fiches historiques sans aucune unité : matérialiser le solde
                # existant, jamais compléter une fiche déjà tracée.
                if not product_has_tracked_units(db, produit):
                    for _ in range(stock_available):
                        create_generated_unit(db, produit_id=produit.id, enterprise_id=enterprise_id)
                unites_dispo = db.query(UniteProduit).filter(
                    UniteProduit.produit_id == produit.id,
                    UniteProduit.enterprise_id == enterprise_id,
                    func.lower(func.trim(func.coalesce(UniteProduit.statut, ""))) == "disponible"
                ).with_for_update().limit(ligne_data.quantite).all()

                if len(unites_dispo) < ligne_data.quantite:
                    raise HTTPException(status_code=400, detail=f"Pas assez d'unités disponibles pour {produit.nom}")

                for unite in unites_dispo:
                    unite.statut = "en cours"
                    unite.commande_vente_id = commande.id
                    unite.date_modification = datetime.utcnow()
                    
            # 🔁 Mise à jour du stock disponible APRÈS modification des unités
            db.flush()  # autoflush=False : inclure cette réservation dans le comptage.
            produit.quantite = count_available_units(db, produit.id, enterprise_id)
            if produit.quantite < 3:
                low_stock[produit.id] = dict(
                    produit_id=produit.id, nom=produit.nom,
                    image_url=produit.image_url, disponible=produit.quantite,
                )
                
            # 🧠 Création d'un enregistrement ClientProduit
            client_produit = ClientProduit(
                client_id=client.id,
                commande_id=commande.id,
                produit_id=produit.id,
                nom_produit=produit.nom,
                categorie_produit=(
                    produit.categorie.nom if produit.categorie else None
                ),
                prix_unitaire_backup=produit.prix_vente,
                quantite=ligne_data.quantite,
                prix_unitaire=prix_utilise,
                date_achat=commande.date_commande,
                enterprise_id=enterprise_id,
            )
            db.add(client_produit)
        
    

    # Calcul des totaux de la commande
    if not current_user.is_main_user:
        taux_tva = current_user.tva
    else:
        taux_tva = current_user.tva

    taux_tva = taux_tva or 0.0

    commande.total_ht = total_ht
    commande.tva = taux_tva * total_ht if data.tva_appliquee else 0
    commande.total_ttc = total_ht + commande.tva

    db.flush()

    date_achat = commande.date_commande or datetime.utcnow()

    # Déterminer le type de suivi selon le statut
    if data.statut == "validée":
        type_followup = "fidélisation"
    elif data.statut == "en_attente":
        type_followup = "relance_paiement"
    else:
        type_followup = None  # proforma, devis, etc. => pas de suivi

    if type_followup and subscription_access.has_feature("client_followup"):
        if type_followup == "fidélisation":
            first_delay_days = getattr(
                client, "followup_thank_you_delay_days", 1
            )
        else:
            first_delay_days = 2
        followup = ClientFollowup(
            user_id=parent_user_id,
            enterprise_id=enterprise_id,
            client_id=commande.client_id,
            commande_id=commande.id,
            date_achat=date_achat,
            statut=FollowupStatus.en_attente,
            date_prochain_envoi=date_achat + timedelta(days=first_delay_days),
            delai_avant_relance=first_delay_days,
            payment_reminder_enabled=True,
            type_followup=type_followup,
        )

        db.add(followup)
        db.flush()

        log_action(
            db=db,
            current_user=current_user,
            action="Suivi client activé",
            commit=False,
            type_entite="client_followup",
            entite_id=followup.id,
            details=f"Suivi {followup.type_followup} pour commande #{commande.id} du client {client.nom}"
        )


    db.refresh(commande)

    # Log d'action général de la commande
    log_action(
        db=db,
        current_user=current_user,
        action="Bordereau de vente ou de Livrable Effectuer",
        commit=False,
        type_entite="commande_vente",
        entite_id=commande.id,
        details=f"Commande #{commande.id} pour Client {client.nom} — Total TTC: {commande.total_ttc:.2f} {current_user.devise}"
    )

    # Génération et exportation de la facture en PDF
    can_use_professional_invoice = subscription_access.has_feature(
        "professional_invoice"
    )
    facture = generate_facture_from_commande(
        db,
        commande,
        "vente",
        professional_invoice=can_use_professional_invoice,
        current_actor=current_user,
        official_date=data.invoice_date,
        commit=False,
    )
    return {
        "message": "Commande vente creee",
        "low_stock": list(low_stock.values()),
        "commande_id": commande.id,
        "facture_id": facture.id,
        "facture": None,
    }

# ➕ Créer une commande achat
@router_achats.post("/")
def create_commande_achat(
    data: CommandeAchatCreate,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin,  RoleEnum.gestionnaire_stock]))
):
    _ensure_main_account(current_user)
    parent_user_id = actor_owner_id(current_user)
    enterprise_id = actor_enterprise_id(current_user)
    enforce_invoice_quota(db, current_user)
    fournisseur = db.query(Fournisseur).filter(
        Fournisseur.id == data.fournisseur_id,
        enterprise_scope_filter(Fournisseur, current_user),
    ).first()
    if not fournisseur:
        raise HTTPException(status_code=404, detail="Fournisseur non trouvé")

    try:
        commande = CommandeAchat(
            fournisseur_id=data.fournisseur_id,
            tva_appliquee=data.tva_appliquee,
            user_id=parent_user_id,
            enterprise_id=enterprise_id,
            statut=data.statut,
        )
        db.add(commande)
        # L'ID est requis pour les lignes et les unités, sans valider une
        # commande partielle en base.
        db.flush()

        total_ht = 0.0
        for ligne_data in data.lignes:
            # Le verrou empêche deux achats simultanés de modifier le même
            # stock sans voir les changements de l'autre transaction.
            produit = db.query(Produit).filter(
                Produit.id == ligne_data.produit_id,
                enterprise_scope_filter(Produit, current_user),
                Produit.date_suppression.is_(None),
            ).with_for_update().first()
            if not produit:
                raise HTTPException(status_code=400, detail="Produit non trouvé")

            prix_utilise = (
                ligne_data.prix_unitaire
                if ligne_data.prix_unitaire is not None
                else produit.prix_achat
            )
            if prix_utilise is None or prix_utilise < 0:
                raise HTTPException(
                    status_code=400,
                    detail=f"Prix d'achat invalide pour {produit.nom}",
                )

            total_ligne = prix_utilise * ligne_data.quantite
            total_ht += total_ligne
            produit.prix_achat = prix_utilise

            db.add(LigneCommandeAchat(
                commande_id=commande.id,
                produit_id=produit.id,
                description=produit.nom,
                quantite=ligne_data.quantite,
                prix_unitaire=prix_utilise,
                total_ligne=total_ligne,
                enterprise_id=enterprise_id,
            ))

            for _ in range(ligne_data.quantite):
                create_generated_unit(
                    db,
                    produit_id=produit.id,
                    suffix=fournisseur.nom,
                    commande_achat_id=commande.id,
                )

            # La quantité affichée reste dérivée des unités réellement
            # disponibles, même après une suppression définitive du stock.
            produit.quantite = db.query(UniteProduit).filter(
                UniteProduit.produit_id == produit.id,
                UniteProduit.statut == "disponible",
            ).count()

        taux_tva = (
            current_user.main_user.tva
            if not current_user.is_main_user
            else current_user.tva
        ) or 0.0
        commande.total_ht = total_ht
        commande.tva = taux_tva * total_ht if data.tva_appliquee else 0
        commande.total_ttc = total_ht + commande.tva

        db.flush()
        access = resolve_subscription_access(db, current_user)
        generate_facture_from_commande(
            db, commande, "achat",
            professional_invoice=access.has_feature("professional_invoice"),
            current_actor=current_user,
            official_date=data.invoice_date,
            commit=False,
        )
        log_action(
            db=db, current_user=current_user, action="Création  achat",
            type_entite="commande_achat", entite_id=commande.id,
            details=f"Commande #{commande.id} pour fournisseur {fournisseur.nom} — Total TTC: {commande.total_ttc:.2f}",
            commit=False,
        )
        # Commande, stock, facture et historique forment une seule transaction.
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as error:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="L'achat n'a pas pu être enregistré. Aucune modification partielle n'a été conservée.",
        ) from error

    
    return {"message": "Commande achat creee", "commande_id": commande.id}

# 📋 Lister les commandes ventes
@router_ventes.get("/", response_model=list[CommandeVenteOut])
def get_commandes_ventes(
    start: Optional[str] = None,
    search: Optional[str] = Query(None, max_length=120),
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.caissier,  RoleEnum.commercial, RoleEnum.gestionnaire_stock]))
):
    parent_user_id = actor_owner_id(current_user)
    query = db.query(CommandeVente).filter(
        enterprise_scope_filter(CommandeVente, current_user)
    )
    if start:
        date_start = datetime.strptime(start, "%Y-%m-%d").date()
        query = query.filter(CommandeVente.date_commande >= date_start)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(or_(
            CommandeVente.client.has(Client.nom.ilike(term)),
            CommandeVente.client.has(Client.telephone.ilike(term)),
            CommandeVente.lignes.any(or_(
                LigneCommandeVente.description.ilike(term),
                LigneCommandeVente.produit.has(Produit.nom.ilike(term)),
            )),
        ))
    commandes = query.order_by(
            CommandeVente.date_commande.desc(), CommandeVente.id.desc()
        ).offset(offset).limit(limit).all()
    summaries = _sales_product_summaries(db, [item.id for item in commandes])
    return [
        _serialize_commande_vente(
            commande,
            product_summary=summaries.get(commande.id),
            include_lines=False,
        )
        for commande in commandes
    ]


@router_ventes.get("/stats/count", response_model=dict)
def count_commandes_ventes(
    start: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.caissier, RoleEnum.commercial, RoleEnum.gestionnaire_stock])),
):
    query = db.query(func.count(CommandeVente.id)).filter(
        enterprise_scope_filter(CommandeVente, current_user)
    )
    if start:
        query = query.filter(
            CommandeVente.date_commande >= datetime.strptime(start, "%Y-%m-%d").date()
        )
    return {"count": int(query.scalar() or 0)}

# 🔍 Détail d'une commande vente
@router_ventes.get("/{commande_id}", response_model=CommandeVenteOut)
def get_commande_vente(
    commande_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.caissier,  RoleEnum.commercial, RoleEnum.gestionnaire_stock]))
):
    parent_user_id = actor_owner_id(current_user)
    commande = db.query(CommandeVente).options(
        selectinload(CommandeVente.lignes).selectinload(LigneCommandeVente.produit)
    ).filter(
        CommandeVente.id == commande_id,
        enterprise_scope_filter(CommandeVente, current_user),
    ).first()
    if not commande:
        raise HTTPException(status_code=404, detail="Commande vente non trouvée")
    return _serialize_commande_vente(commande)

# 📋 Lister les commandes achats
@router_achats.get("/", response_model=list[CommandeAchatOut])
def get_commandes_achats(
    start: Optional[str] = None,
    search: Optional[str] = Query(None, max_length=120),
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin,  RoleEnum.gestionnaire_stock]))
):  
    _ensure_main_account(current_user)
    parent_user_id = actor_owner_id(current_user)
    query = db.query(CommandeAchat).filter(
        enterprise_scope_filter(CommandeAchat, current_user)
    )
    if start:
        date_start = datetime.strptime(start, "%Y-%m-%d").date()
        query = query.filter(CommandeAchat.date_commande >= date_start)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(or_(
            CommandeAchat.fournisseur.has(Fournisseur.nom.ilike(term)),
            CommandeAchat.fournisseur.has(Fournisseur.telephone.ilike(term)),
            CommandeAchat.lignes.any(or_(
                LigneCommandeAchat.description.ilike(term),
                LigneCommandeAchat.produit.has(Produit.nom.ilike(term)),
            )),
        ))
    commandes = query.order_by(
            CommandeAchat.date_commande.desc(), CommandeAchat.id.desc()
        ).offset(offset).limit(limit).all()
    summaries = _purchase_product_summaries(db, [item.id for item in commandes])
    return [
        _serialize_commande_achat(
            commande,
            product_summary=summaries.get(commande.id),
            include_lines=False,
        )
        for commande in commandes
    ]


@router_achats.get("/stats/count", response_model=dict)
def count_commandes_achats(
    start: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock])),
):
    _ensure_main_account(current_user)
    query = db.query(func.count(CommandeAchat.id)).filter(
        enterprise_scope_filter(CommandeAchat, current_user)
    )
    if start:
        query = query.filter(
            CommandeAchat.date_commande >= datetime.strptime(start, "%Y-%m-%d").date()
        )
    return {"count": int(query.scalar() or 0)}

# 🔍 Détail d'une commande achat
@router_achats.get("/{commande_id}", response_model=CommandeAchatOut)
def get_commande_achat(
    commande_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin,  RoleEnum.gestionnaire_stock]))
):
    _ensure_main_account(current_user)
    parent_user_id = actor_owner_id(current_user)
    commande = db.query(CommandeAchat).options(
        selectinload(CommandeAchat.lignes).selectinload(LigneCommandeAchat.produit)
    ).filter(
        CommandeAchat.id == commande_id,
        enterprise_scope_filter(CommandeAchat, current_user),
    ).first()
    if not commande:
        raise HTTPException(status_code=404, detail="Commande achat non trouvée")
    return _serialize_commande_achat(commande)
