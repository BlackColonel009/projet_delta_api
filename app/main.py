# app/main.py

from datetime import datetime
from fastapi import FastAPI, Depends, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from jose import JWTError
import jwt
from app.repo_scheduler.scheduler import start_scheduler
from app.utils.policy import afficher_banner
from app.routes import admin_subscription, app_download, auth, client_produit, depot, depot_service, depot_tarif, enterprise_context, facture_depot, followup, galerie, laundry, legacy_migration, platform_contact_link, property_rental, rapport_financier, stock_arrival, subscription_plan, subscription_request, tutoriel, vehicle_rental  # Tu ajouteras d'autres routes ici
from app.config import settings
from app.routes import client
from app.routes import produit
from app.routes import categorie
from app.routes import fournisseur
from app.routes import intervention
from app.routes import historique_intervention
from app.routes import historique_general
from app.routes import commande
from app.routes import facture
from app.routes import facture_pdf
from app.routes import paiement
from app.utils.logger import log_action
from app.routes import dashboard_financier
from app.routes import depense
from app.routes import export_financier
from app.routes import entreprise
from app.routes import scanqr
from app.routes import upload
from app.routes import File 
from app.routes import unite_produit
from app.routes import rapport
from app.routes import notification
from app.routes import reset
from app.routes import public_contact
from app.routes import purchase_note
from app.routes import assembly
from app.utils.security import (
    hash_password, verify_password, create_access_token,
    get_current_user, get_current_sub_user,
    require_role, require_any_role, require_super_user
)
from app.utils.subscription_guard import require_subscription_feature


app = FastAPI(
    title="Projet DELTA API",
    description="API de gestion d'entreprise (petite, moyenne, grande) 📊",
    version="1.0.0"
)

# Middleware CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Tu pourras restreindre plus tard
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

afficher_banner()

# Inclusion des routes
app.include_router(auth.router, prefix="/auth", tags=["Authentification"])

app.mount("/static", StaticFiles(directory="upload"), name="static")

app.include_router(admin_subscription.router)
app.include_router(subscription_plan.router)
app.include_router(subscription_request.router)
from app.routes import news
app.include_router(news.router)
app.include_router(app_download.router)
app.include_router(platform_contact_link.router)

app.include_router(client.router)

app.include_router(produit.router)

app.include_router(
    depot_service.router,
    dependencies=[Depends(require_subscription_feature("depots"))],
)

app.include_router(
    depot.router,
    dependencies=[Depends(require_subscription_feature("depots"))],
)

app.include_router(
    depot_tarif.router,
    dependencies=[Depends(require_subscription_feature("depots"))],
)

app.include_router(galerie.router)

app.include_router(categorie.router)

app.include_router(fournisseur.router)
app.include_router(purchase_note.router)

app.include_router(
    intervention.router,
    dependencies=[Depends(require_subscription_feature("interventions"))],
)

app.include_router(
    historique_intervention.router,
    dependencies=[Depends(require_subscription_feature("interventions"))],
)

app.include_router(historique_general.router)

app.include_router(facture.router)

app.include_router(facture_pdf.router)

app.include_router(
    facture_depot.router,
    dependencies=[Depends(require_subscription_feature("depots"))],
)

app.include_router(commande.router_ventes)

app.include_router(commande.router_achats)

app.include_router(paiement.router)

app.include_router(
    dashboard_financier.router,
    dependencies=[Depends(require_subscription_feature("financial_dashboard"))],
)

app.include_router(depense.router)

app.include_router(
    export_financier.router,
    dependencies=[Depends(require_subscription_feature("advanced_exports"))],
)

app.include_router(entreprise.router)
app.include_router(enterprise_context.router)
app.include_router(laundry.router)
app.include_router(vehicle_rental.router)
app.include_router(property_rental.router)
app.include_router(legacy_migration.router)
app.include_router(stock_arrival.router)
app.include_router(assembly.router)

app.include_router(
    scanqr.router,
    dependencies=[Depends(require_subscription_feature("basic_qr"))],
)

app.include_router(upload.router)

app.include_router(
    unite_produit.router,
    dependencies=[Depends(require_subscription_feature("basic_qr"))],
)

app.include_router(client_produit.router)

app.include_router(
    rapport.router,
    dependencies=[Depends(require_subscription_feature("reports"))],
)

app.include_router(
    rapport_financier.router,
    dependencies=[Depends(require_subscription_feature("reports"))],
)

app.include_router(notification.router)

# ou facture_pdf selon ton fichier
app.include_router(File.router)

app.include_router(tutoriel.router)

app.include_router(reset.router)
app.include_router(public_contact.router)

app.include_router(
    followup.router_followup,
    dependencies=[Depends(require_subscription_feature("client_followup"))],
)


TRADE_CARE_BANNER = r"""
████████╗██████╗  █████╗ ██████╗ ███████╗     ██████╗ █████╗ ██████╗ ███████╗
╚══██╔══╝██╔══██╗██╔══██╗██╔══██╗██╔════╝    ██╔════╝██╔══██╗██╔══██╗██╔════╝
   ██║   ██████╔╝███████║██║  ██║█████╗      ██║     ███████║██████╔╝█████╗
   ██║   ██╔══██╗██╔══██║██║  ██║██╔══╝      ██║     ██╔══██║██╔══██╗██╔══╝
   ██║   ██║  ██║██║  ██║██████╔╝███████╗    ╚██████╗██║  ██║██║  ██║███████╗
   ╚═╝   ╚═╝  ╚═╝╚═╝  ╚═╝╚═════╝ ╚══════╝     ╚═════╝╚═╝  ╚═╝╚═╝  ╚═╝╚══════╝
""".strip()


# Route d'accueil de l'API
@app.get("/", tags=["Test"], response_class=PlainTextResponse)
def read_root():
    return f"\n\nBienvenue sur l’API: \n \n\n{TRADE_CARE_BANNER} 🚀"

@app.head("/")
def head_root():
    return JSONResponse(content=None)
# @app.get("/dashboard/manager", dependencies=[Depends(require_role("manager"))])
# def manager_dashboard():
#     return {"message": "Bienvenue Manager 👨‍💼"}

# @app.get("/shared", dependencies=[Depends(require_any_role(["viewer", "editor", "manager"]))])
# def shared_dashboard():
#     return {"message": "Accès pour plusieurs rôles 👥"}



@app.on_event("startup")
def startup_event():
    start_scheduler()



@app.middleware("http")
async def sliding_token_middleware(request: Request, call_next):
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ")[1]
        try:
            payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
            exp = payload.get("exp")
            sub = payload.get("sub")
            role = payload.get("role", None)
            super_user = payload.get("super", False)

            now = datetime.utcnow().timestamp()
            # ⏱ Si le token expire dans moins de 5 minutes
            if exp and now > exp - 300:
                new_token = create_access_token({
                    "sub": sub,
                    "role": role,
                    "super": super_user
                })

                response: Response = await call_next(request)
                response.headers["x-new-token"] = new_token
                return response
        except JWTError:
            pass

    return await call_next(request)

