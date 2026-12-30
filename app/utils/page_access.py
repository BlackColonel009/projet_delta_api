"""Page visibility and read permissions. Never grant writes or ownership."""
from fastapi import HTTPException

PREFIXES = {
    "produits": "products", "galerie": "products", "unites-produit": "units",
    "scanqr": "scanner", "commandes-ventes": "sales", "categories": "categories",
    "clients": "contacts", "client-produits": "contacts", "fournisseurs": "contacts",
    "followups": "contacts", "interventions": "interventions", "historiques": "history",
    "factures": "invoices", "paiements": "invoices", "rapports": "reports",
    "stock-arrivals": "stock_arrivals", "assemblies": "assemblies",
    "depots": "consignment", "depot-services": "consignment",
    "depot-tarifs": "consignment", "factures-depot": "consignment",
    "laundry": "laundry", "vehicle-rental": "vehicle_rental",
    "property-rental": "property_rental", "notifications": "notifications",
    "dashboard": "finance", "depenses": "expenses",
}
PAGES = set(PREFIXES.values()) | {"cash", "map", "dashboard", "tutorials", "settings"}
EXPORTS = {"rapport-complet": "finance", "rapport-depenses": "expenses",
           "rapport-clients": "contacts", "rapport-ventes": "sales", "etat-stock": "products"}


def effective_access(actor):
    if getattr(actor, "is_main_user", False):
        return {}
    role = str(getattr(actor, "role", "")).lower()
    cashier = role in {"admin", "directeur", "caissier(e)"}
    return {"cash": cashier or role == "comptable", "expenses": cashier,
            "commerce_finance": cashier or role == "comptable",
            **(getattr(actor, "page_access", None) or {})}


def pages_for(path):
    root, _, rest = path.strip("/").partition("/")
    part = rest.split("/")[0]
    if root == "scanqr":
        if part == "creer_par_tracabilite":
            return ("scanner", "sales")
        if part in {"find_by_tracabilite", "confirm_add_after_scan"}:
            return ("scanner", "products")
    if root == "enterprises":
        if part == "group-dashboard" or rest.endswith(("/finance-dashboard", "/finance-report")):
            return ("map", "finance")
        if rest == "finance-dashboard":
            return ("finance",)
        if rest == "context/select" or part == "group-search":
            return ("map",)
    if root == "dashboard" and part == "caisse":
        return ("cash",)
    if root == "depenses" and part == "sources":
        return ("expenses", "cash")
    if root == "notifications" and part == "daily-reminder":
        return ()
    if root == "historiques" and part == "interventions":
        return ("interventions",)
    if root == "rapports" and part in {"annuel", "annees-disponibles"}:
        return ("finance",)
    if root == "export":
        return (EXPORTS[part],) if part in EXPORTS else ()
    return (PREFIXES[root],) if root in PREFIXES else ()


def check_pages(actor, path):
    overrides = getattr(actor, "page_access", None) or {}
    if any(overrides.get(key) is False for key in pages_for(path)):
        raise HTTPException(403, "Accès à cette rubrique désactivé par le responsable.")


def check_request(actor, request):
    path = request.scope["path"]
    check_pages(actor, path)
    if request.method not in {"GET", "HEAD"} and path.startswith((
        "/auth/facture-theme", "/notifications/daily-reminder", "/rapports/settings/",
        "/rapports/automation/",
    )):
        if (getattr(actor, "page_access", None) or {}).get("settings") is False:
            raise HTTPException(403, "Modification des paramètres désactivée.")


def granted_read(actor, request):
    if request is None or request.method != "GET":
        return False
    path = request.scope["path"].strip("/")
    pages = pages_for(path)
    if len(pages) != 1 or (getattr(actor, "page_access", None) or {}).get(pages[0]) is not True:
        return False
    root, _, rest = path.partition("/")
    # Limit grants to ordinary page reads. Exports, management and settings
    # keep their original role guards even when their parent page is enabled.
    if root == "dashboard":
        return rest not in {"achat/annulees", "vente/annulees"}
    return root in PREFIXES and (
        not rest or rest.isdecimal() or rest in {"stats/count", "summaries", "disponibles", "count"}
    )
