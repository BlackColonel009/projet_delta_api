"""Commerce cash journal. A bill is activity, never a cash receipt by itself."""
from datetime import date, datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import Spacer, TableStyle
from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.model_client import Client
from app.models.model_depense import Depense, CashEnvelope
from app.services.cash_template import cash_template
from app.models.model_enterprise import Enterprise
from app.models.model_facture import Facture, TypeFacture
from app.models.model_fournisseur import Fournisseur
from app.models.model_paiement import Paiement
from app.schemas.user_schema import RoleEnum
from app.services.automatic_work_report_service import _timezone, _utc_bounds
from app.services.enterprise_service import actor_enterprise_id, enterprise_scope_filter
from app.services.invoice_adjustments import money
from app.services.report_design import ReportDesign
from app.utils.permissions import check_role
from app.utils.subscription_guard import require_subscription_feature

router = APIRouter()
access = check_role([RoleEnum.admin, RoleEnum.caissier, RoleEnum.comptable])
Kind = Literal["all", "receipt", "supplier", "expense", "sale"]
TYPES = {
    "all": ("Toutes les activités", "All activity"),
    "receipt": ("Encaissement", "Receipt"),
    "supplier": ("Paiement fournisseur", "Supplier payment"),
    "expense": ("Dépense", "Expense"),
    "sale": ("Vente facturée", "Sale invoiced"),
}
COLUMNS = {
    "time": ("Heure", "Time", 46),
    "kind": ("Activité", "Activity", 86),
    "reference": ("Référence", "Reference", 65),
    "label": ("Tiers / Libellé", "Party / Description", 139),
    "method": ("Mode / Catégorie", "Method / Category", 90),
    "invoice_date": ("Date facture", "Invoice date", 68),
    "sale": ("Facturé TTC", "Invoiced", 73),
    "receipt": ("Entrée", "Inflow", 73),
    "out": ("Sortie", "Outflow", 73),
}


def journal(db, actor, day=None, kind="all", method=None):
    company = db.get(Enterprise, actor_enterprise_id(actor))
    if not company or company.business_type != "commerce":
        raise HTTPException(409, "La caisse commerciale nécessite une entreprise de commerce.")
    zone = _timezone(company.timezone)
    today = datetime.now(zone).date()
    day = day or today
    if day < date(2000, 1, 1) or day > today:
        raise HTTPException(422, "Date de caisse invalide.")
    start, end = _utc_bounds(day, company.timezone)

    def scope(model):
        return enterprise_scope_filter(model, actor)

    def local(value):
        return value.replace(tzinfo=timezone.utc).astimezone(zone)

    active = and_(scope(Facture), Facture.type.in_([TypeFacture.vente, TypeFacture.achat]),
                  func.lower(func.trim(func.coalesce(Facture.statut, ""))).notin_(
                      ["annulée", "annulee", "annulé", "annule", "cancelled",
                       "canceled", "brouillon", "devis", "proforma"]))
    client_join = and_(Client.id == Facture.client_id, scope(Client))
    payments = db.query(
        Paiement.id, Paiement.date_paiement, Paiement.montant, Paiement.moyen_paiement,
        Facture.id, Facture.type, Facture.date_creation, Client.nom, Fournisseur.nom,
    ).select_from(Paiement).join(Facture, Facture.id == Paiement.facture_id).outerjoin(
        Client, client_join).outerjoin(Fournisseur, and_(
            Fournisseur.id == Facture.fournisseur_id, scope(Fournisseur))).filter(
        active, scope(Paiement), Paiement.date_paiement.between(start, end))
    sales = db.query(Facture.id, Facture.date_creation, Facture.total_ttc, Client.nom).outerjoin(
        Client, client_join).filter(active, Facture.type == TypeFacture.vente,
                                   Facture.date_creation.between(start, end))
    expenses = db.query(Depense.id, Depense.date_depense, Depense.montant,
                        Depense.libelle, Depense.categorie, Paiement.id, Paiement.facture_id,
                        CashEnvelope.id, CashEnvelope.name).select_from(Depense).outerjoin(
        Paiement, and_(Paiement.id == Depense.payment_id, scope(Paiement))).outerjoin(
        CashEnvelope, and_(CashEnvelope.id == Depense.envelope_id, CashEnvelope.enterprise_id == company.id)).filter(
        scope(Depense), Depense.date_depense.between(start, end))

    events = []

    def add(at, event, ref, amount, label, detail="", issued=None, payment_id=None, envelope_id=None):
        events.append((at, dict(time=local(at).strftime("%H:%M"), kind=event,
                       payment_id=payment_id, envelope_id=envelope_id,
                       reference=ref, amount=money(amount), label=label or "-",
                       method=(detail or "").strip() or "-",
                       invoice_date=local(issued).strftime("%d/%m/%Y") if issued else "-")))

    for pid, at, amount, mode, fid, nature, issued, client, supplier in payments:
        sale = nature == TypeFacture.vente
        add(at, "receipt" if sale else "supplier", f"P{pid} / F{fid}", amount,
            client if sale else supplier, mode, issued, payment_id=pid if sale else None)
    for fid, at, amount, client in sales:
        add(at, "sale", f"F{fid}", amount, client, issued=at)
    for eid, at, amount, title, category, pid, fid, env, name in expenses:
        ref = f"D{eid}" + (f" / F{fid} / P{pid}" if pid else f" / E{env} ({name})" if env else "")
        add(at, "expense", ref, amount, title, category, payment_id=pid, envelope_id=env)

    events.sort(key=lambda item: (item[0], item[1]["reference"]), reverse=True)
    methods = set()
    totals = {key: money(0) for key in TYPES if key != "all"}
    selected = totals.copy()
    rows = []
    for _, item in events:
        event = item["kind"]
        totals[event] += item["amount"]
        if kind != "all" and event != kind:
            continue
        if item["method"] != "-":
            methods.add(item["method"])
        if not method or method == item["method"]:
            selected[event] += item["amount"]
            rows.append(item)
    totals["net"] = totals["receipt"] - totals["supplier"] - totals["expense"]
    return company, dict(day=day, today=today, name=company.name, currency=company.currency or "XOF",
                         zone=str(zone), totals=totals, methods=sorted(methods), rows=rows,
                         count=len(rows), kind=kind, method=method, selected=selected)


def cash_pdf(company, data, columns, en):
    if not columns or len(set(columns)) != len(columns) or not set(columns) <= COLUMNS.keys():
        raise HTTPException(422, "Colonnes de caisse invalides.")
    lang = int(en)
    design = ReportDesign(SimpleNamespace(societe_ou_entreprise=company.name,
                          logo_entreprise=company.logo_url, app_theme=company.app_theme))
    def fmt(value):
        return f"{value:,.2f}".replace(",", " ").removesuffix(".00")

    totals = data["totals"]
    date_text = data["day"].strftime("%d/%m/%Y")
    story = [design.p("Daily cash journal" if en else "Journal de caisse", "Title"),
             design.p(f"{date_text}   /   {data['zone']}   /   {data['currency']}", "Heading2"),
             design.p("Full day · all payment methods" if en else "Journée complète · tous modes de paiement"),
             design.table(["Invoiced", "Received", "Suppliers", "Expenses", "Net flow"] if en else
                          ["Facturé TTC", "Encaissé", "Fournisseurs", "Dépenses", "Flux net"],
                          [[fmt(totals[k]) for k in ("sale", "receipt", "supplier", "expense", "net")]],
                          [144]*5),
             Spacer(1, 10),
             design.p("Net = receipts - supplier payments - expenses. Issued invoices are not cash movements."
                      if en else "Net = encaissements - paiements fournisseurs - dépenses. Les factures émises ne sont pas des entrées d’argent."),
             design.p(" · ".join(filter(None, [TYPES[data["kind"]][lang], data["method"],
                      str(data["count"]) + (" row" if en else " ligne")
                      + ("" if data["count"] == 1 else "s")])), "Heading2")]
    if data["method"] or data["kind"] != "all":
        story.append(design.p("   /   ".join(
            f"{TYPES[key][lang]} : {fmt(value)}" for key, value in data["selected"].items() if value
        )))
    rows = []
    for row in data["rows"]:
        event = row["kind"]
        values = dict(row, kind=TYPES[event][lang], sale="-", receipt="-", out="-")
        values[event if event in ("sale", "receipt") else "out"] = fmt(row["amount"])
        rows.append([values[key] for key in columns])
    if rows:
        weights = [COLUMNS[key][2] for key in columns]
        table = design.table([COLUMNS[key][lang] for key in columns], rows,
                             [720 * w / sum(weights) for w in weights])
        table.splitInRow = 1
        table.setStyle(TableStyle([("ALIGN", (i,1), (i,-1), "RIGHT")
                                   for i, key in enumerate(columns) if key in ("receipt","sale","out")]))
        story.append(table)
    else:
        story.append(design.p("No activity for this filter." if en else "Aucune activité pour ce filtre."))
    buffer = BytesIO()
    design.build(buffer, story, landscape(A4))
    return buffer.getvalue()


@router.get("/caisse/canevas", dependencies=[Depends(require_subscription_feature("advanced_exports"))])
def blank_cash(copies: int = Query(1, ge=1, le=31), en: bool = False,
               db: Session = Depends(get_db), actor=Depends(access)):
    company = db.get(Enterprise, actor_enterprise_id(actor))
    return Response(cash_template(company, copies, en), media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="canevas-caisse.pdf"'})


@router.get("/caisse/source")
def source_detail(kind: Literal["payment","envelope"], source_id: int,
                  db: Session = Depends(get_db), actor=Depends(access)):
    from app.services.cash_sources import receipts
    if kind == "payment":
        source = receipts(db,actor).filter(Paiement.id==source_id).first()
        column = Depense.payment_id
    else:
        source = db.query(CashEnvelope).filter(CashEnvelope.id==source_id,
            CashEnvelope.enterprise_id==actor_enterprise_id(actor)).first()
        column = Depense.envelope_id
    if not source:
        raise HTTPException(404, "Source introuvable.")
    amount = money(source.montant if kind=="payment" else source.amount)
    expenses = db.query(Depense).filter(column==source_id,enterprise_scope_filter(Depense,actor)
                 ).order_by(Depense.date_depense.desc()).all()
    spent = sum((money(e.montant) for e in expenses), money(0))
    zone = _timezone(db.get(Enterprise,actor_enterprise_id(actor)).timezone)
    return dict(amount=amount, spent=spent, remaining=amount-spent,
        label=f"F{source.facture_id} / P{source.id}" if kind=="payment" else source.name,
        rows=[dict(label=e.libelle, amount=e.montant,
              day=e.date_depense.replace(tzinfo=timezone.utc).astimezone(zone).strftime("%d/%m/%Y"))
              for e in expenses])


@router.get("/caisse")
def get_cash(day: date | None = None, kind: Kind = "all", method: str | None = None,
             offset: int = Query(0, ge=0), db: Session = Depends(get_db), actor=Depends(access)):
    _, data = journal(db, actor, day, kind, method)
    data["rows"] = data["rows"][offset:offset+40]
    return data


@router.get("/caisse/pdf", dependencies=[Depends(require_subscription_feature("advanced_exports"))])
def get_cash_pdf(day: date, columns: str, kind: Kind = "all", method: str | None = None,
                 en: bool = False, db: Session = Depends(get_db), actor=Depends(access)):
    company, data = journal(db, actor, day, kind, method)
    return Response(cash_pdf(company, data, columns.split(","), en), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="caisse-{day}.pdf"'})
