from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from io import BytesIO
import qrcode
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
import json
from PIL import Image
from app.models.model_produit import Produit
from app.models.model_commande import CommandeVente, LigneCommandeVente
from datetime import datetime
from app.schemas.scanqr_schema import ScanQRInput, ProduitCreateViaScan, VenteTracabiliteInput
from app.database import get_db
from app.utils.security import get_current_user
from app.utils.permissions import check_role
from app.schemas.user_schema import RoleEnum
from app.utils.logger import log_action
from app.models.model_unite_produit import UniteProduit
from app.services.enterprise_service import actor_enterprise_id, enterprise_scope_filter
from app.utils.permissions import All_required
from app.services.unit_reassignment_service import (
    count_available_units,
    refresh_available_product_quantity,
    normalize_unit_status,
)
from app.utils.subscription_guard import require_subscription_feature


router = APIRouter(prefix="/scanqr", tags=["QR-Code"])

@router.post(
    "/generate_qr",
    dependencies=[Depends(require_subscription_feature("full_qr"))],
)
def generate_qr_codes(
    nombre: int = Query(..., description="Nombre de QR Codes à générer"),
    prefixe: str = Query("TRAC-", description="Préfixe pour la tracabilité"),
    modele_nom_produit: str = Query("Produit", description="Modèle de nom de produit de base"),
    societe: str = Query(..., description="Nom de la société associée"),
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock]))
):
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    x, y = 2 * cm, height - 5 * cm

    for i in range(1, nombre + 1):
        tracabilite = f"{prefixe}{str(i).zfill(5)}"
        qr_data = {
            "nom_produit": f"{modele_nom_produit}-{i}",
            "tracabilite": tracabilite,
            "societe": societe
        }
        qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=10, border=4)
        qr.add_data(json.dumps(qr_data))
        qr.make(fit=True)
        img_qr = qr.make_image(fill_color="black", back_color="white")

        img_buffer = BytesIO()
        img_qr.save(img_buffer, format="PNG")
        img_buffer.seek(0)
        img_pil = Image.open(img_buffer)

        pdf.drawInlineImage(img_pil, x, y, 4*cm, 4*cm)
        pdf.setFont("Helvetica", 8)
        pdf.drawString(x, y - 0.5*cm, f"{qr_data['nom_produit']}")

        x += 6 * cm
        if x > width - 6 * cm:
            x = 2 * cm
            y -= 6 * cm
            if y < 4 * cm:
                pdf.showPage()
                x, y = 2 * cm, height - 3 * cm

    pdf.save()
    buffer.seek(0)
    filename = f"qr-produits-{datetime.now().strftime('%d-%m-%Y')}.pdf"
    
    
    log_action(
        db=db,
        current_user=current_user,
        action="Génération QR codes",
        type_entite="qr_code",
        details=f"{nombre} QR codes générés avec le préfixe '{prefixe}' pour la société '{societe}'"
    )

    
    
    return StreamingResponse(buffer, media_type="application/pdf", headers={"Content-Disposition": f"attachment; filename={filename}"})


@router.post("/scan_and_check")
def scan_and_check(
    data: ScanQRInput,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user)
):
    # 🔍 Étape 1 : Recherche dans UniteProduit
    unite = db.query(UniteProduit).filter(UniteProduit.tracabilite == data.tracabilite).first()

    if unite:
        produit = unite.produit
        if produit.date_suppression:
            raise HTTPException(status_code=410, detail="Produit supprimé. QR Code inutilisable.")

        return {
            "action": "vente",
            "produit_id": produit.id,
            "unite_id": unite.id,
            "nom": produit.nom,
            "prix_vente": produit.prix_vente,
            "quantite": 1,
            "tracabilite": unite.tracabilite,
            "message": "Unité trouvée. Souhaitez-vous lancer une vente ?"
        }

    # 🔍 Étape 2 : S'il n'est pas en UniteProduit, vérifie Produit
    produit = db.query(Produit).filter(Produit.tracabilite == data.tracabilite).first()

    if produit:
        if produit.date_suppression:
            raise HTTPException(status_code=410, detail="Produit supprimé. QR Code inutilisable.")

        return {
            "action": "vente_directe",
            "produit_id": produit.id,
            "nom": produit.nom,
            "prix_vente": produit.prix_vente,
            "quantite": produit.quantite,
            "tracabilite": produit.tracabilite,
            "message": "Produit trouvé sans unité spécifique. Souhaitez-vous lancer une vente ?"
        }

    # 🚫 QR totalement inconnu
    return {
        "action": "ajout",
        "pre_remplir": {
            "nom": data.nom_produit,
            "tracabilite": data.tracabilite,
            "societe": data.societe
        },
        "message": "Unité non trouvée. Voulez-vous l’ajouter ?"
    }




@router.post("/confirm_add_after_scan")
def confirm_add_after_scan(
    data: ProduitCreateViaScan,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock]))
):
    produit_existant = db.query(Produit).filter(Produit.tracabilite == data.tracabilite).first()
    if produit_existant:
        raise HTTPException(status_code=400, detail="Un produit avec cette tracabilité existe déjà.")

    nouveau_produit = Produit(
        nom=data.nom,
        categorie_id=data.categorie_id,
        prix_achat=data.prix_achat,
        prix_vente=data.prix_vente,
        quantite=data.quantite,
        couleur=data.couleur,
        commentaire=data.commentaire,
        tracabilite=data.tracabilite,
        emplacement="magasin",
        date_creation=datetime.utcnow(),
        date_modification=datetime.utcnow()
    )
    db.add(nouveau_produit)
    db.commit()
    db.refresh(nouveau_produit)

    return {
        "message": "Produit ajouté avec succès après scan.",
        "produit_id": nouveau_produit.id,
        "nom": nouveau_produit.nom
    }

@router.get("/find_by_tracabilite/{tracabilite}")
def find_product_by_tracabilite(tracabilite: str, db: Session = Depends(get_db),
                                current_user=Depends(All_required())):
    produit = db.query(Produit).filter(Produit.tracabilite == tracabilite,
                                       enterprise_scope_filter(Produit, current_user)).first()
    if not produit:
        raise HTTPException(status_code=404, detail="Aucun produit trouvé avec cette tracabilité.")
    return {
        "produit_id": produit.id,
        "nom": produit.nom,
        "categorie_id": produit.categorie_id,
        "prix_achat": produit.prix_achat,
        "prix_vente": produit.prix_vente,
        "quantite": produit.quantite,
        "etat": produit.etat,
        "emplacement": produit.emplacement,
        "tracabilite": produit.tracabilite
    }



@router.post("/creer_par_tracabilite")
def creer_vente_par_tracabilite(
    data: VenteTracabiliteInput,
    db: Session = Depends(get_db),
    current_user=Depends(check_role([RoleEnum.admin, RoleEnum.gestionnaire_stock]))
):
    parent_user_id = (
        current_user.id if current_user.is_main_user
        else current_user.parent_user_id
    )
    enterprise_id = actor_enterprise_id(current_user)
    unite = db.query(UniteProduit).filter(
        UniteProduit.tracabilite == data.tracabilite,
        UniteProduit.enterprise_id == enterprise_id,
    ).with_for_update().first()
    if not unite:
        raise HTTPException(status_code=404, detail="Unité non trouvée.")

    if normalize_unit_status(unite.statut) != "disponible":
        raise HTTPException(status_code=400, detail=f"Unité déjà utilisée : statut = {unite.statut}")

    produit = unite.produit
    if not produit or produit.user_id != parent_user_id:
        raise HTTPException(status_code=404, detail="Unité non trouvée.")

    if data.quantite != 1:
        raise HTTPException(
            status_code=400,
            detail="Un code QR identifie une seule unité : la quantité vendue doit être 1.",
        )
    if count_available_units(db, produit.id, enterprise_id) < 1:
        raise HTTPException(status_code=400, detail="Aucune unité QR disponible pour cette vente.")

    prix_unitaire = produit.prix_vente
    total_ht = prix_unitaire * data.quantite
    tva = 18 if data.tva_appliquee else 0
    total_ttc = total_ht * (1 + tva / 100)

    commande = CommandeVente(
        client_id=data.client_id if data.client_id else 1,
        date_commande=datetime.utcnow(),
        total_ht=total_ht,
        total_ttc=total_ttc,
        tva=tva,
        tva_appliquee=data.tva_appliquee,
        statut="validée",
        user_id=parent_user_id,
    )
    db.add(commande)
    db.commit()
    db.refresh(commande)

    ligne = LigneCommandeVente(
        commande_id=commande.id,
        produit_id=produit.id,
        description=produit.nom,
        quantite=data.quantite,
        prix_unitaire=prix_unitaire,
        cout_achat_unitaire=float(produit.prix_achat or 0),
        total_ligne=total_ht,
        user_id=parent_user_id,
    )
    db.add(ligne)

    # ✅ Marquer l’unité comme vendue
    unite.statut = "vendu"
    # Conserve le lien de vente pour l’historique client et les exports produit.
    unite.commande_vente_id = commande.id

    # ✅ Diminuer le stock produit (si encore utilisé en doublon)
    db.flush()
    refresh_available_product_quantity(db, produit.id)

    db.commit()

    # ✅ Log
    log_action(
        db=db,
        current_user=current_user,
        action="Vente par QR",
        type_entite="unite_produit",
        entite_id=unite.id,
        details=f"Unité {unite.tracabilite} vendue (produit: {produit.nom}, quantité: {data.quantite})"
    )

    return {
        "message": "Vente réalisée avec succès.",
        "commande_id": commande.id,
        "produit": produit.nom,
        "quantite_vendue": data.quantite,
        "total_ht": round(total_ht, 2),
        "total_ttc": round(total_ttc, 2),
        "stock_restant": produit.quantite,
        "tracabilite": unite.tracabilite
    }
