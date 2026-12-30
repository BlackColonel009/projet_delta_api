"""One row per customer, independent of the mobile catalogue pagination."""
from datetime import date, datetime, time, timedelta
from io import BytesIO
from types import SimpleNamespace
from typing import Literal

from fastapi import HTTPException
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import Spacer
from sqlalchemy import and_, case, func, true

from app.models.model_client import Client
from app.models.model_enterprise import Enterprise
from app.models.model_facture import Facture, TypeFacture
from app.models.model_paiement import Paiement
from app.services.enterprise_service import actor_enterprise_id, enterprise_scope_filter
from app.services.invoice_adjustments import money
from app.services.report_design import ReportDesign, company_owner
from app.utils.i18n import language_of


Activity = Literal["all", "buyers", "inactive", "never", "repeat", "due", "settled"]
Contact = Literal["all", "phone", "email", "both", "no_phone", "no_email"]
Sorting = Literal["name", "recent", "amount", "due", "frequency"]


def customer_rows(db, actor, start=None, end=None, activity="all", contact="all",
                  sort="name", new_only=False, *, as_query=False):
    if (start is None) != (end is None) or (start and (start > end or end == date.max)):
        raise HTTPException(422, "Sélectionnez une période complète et valide.")
    if new_only and not start:
        raise HTTPException(422, "Précisez la période de création des clients.")

    def period(column):
        if not start:
            return true()
        return and_(column >= datetime.combine(start, time.min),
                    column < datetime.combine(end + timedelta(days=1), time.min))

    paid = db.query(
        Paiement.facture_id.label("invoice_id"),
        func.sum(Paiement.montant).label("amount"),
    ).filter(enterprise_scope_filter(Paiement, actor)).group_by(Paiement.facture_id).subquery()
    issued = period(Facture.date_creation)
    balance = Facture.total_ttc - func.coalesce(paid.c.amount, 0)
    stats = db.query(
        Facture.client_id.label("client_id"),
        func.count(case((issued, Facture.id))).label("orders"),
        func.max(case((Facture.date_creation < datetime.combine(end + timedelta(days=1), time.min)
                       if end else true(), Facture.date_creation))).label("last_date"),
        func.sum(Facture.total_ttc).label("lifetime"),
        func.sum(case((issued, Facture.total_ttc), else_=0)).label("amount"),
        func.sum(case((and_(issued, balance > 0), balance), else_=0)).label("due"),
    ).outerjoin(paid, paid.c.invoice_id == Facture.id).filter(
        enterprise_scope_filter(Facture, actor),
        Facture.type == TypeFacture.vente,
        Facture.client_id.isnot(None),
        ~func.lower(func.trim(func.coalesce(Facture.statut, ""))).like("annul%"),
        func.lower(func.trim(func.coalesce(Facture.statut, ""))).notin_(
            ["brouillon", "devis", "proforma", "cancelled", "canceled"]
        ),
    ).group_by(Facture.client_id).subquery()

    orders = func.coalesce(stats.c.orders, 0)
    amount = func.coalesce(stats.c.amount, 0)
    due = func.coalesce(stats.c.due, 0)
    query = db.query(
        Client.id, Client.nom, Client.telephone, Client.email, Client.date_creation,
        orders.label("orders"), stats.c.last_date, amount.label("amount"), due.label("due"),
    ).outerjoin(stats, stats.c.client_id == Client.id).filter(
        enterprise_scope_filter(Client, actor),
        {"all": true(), "buyers": orders > 0, "inactive": orders == 0,
         "never": stats.c.client_id.is_(None), "repeat": orders >= 2,
         "due": due >= 0.005, "settled": and_(orders > 0, due < 0.005)}[activity],
    )
    if end and activity == "inactive":
        query = query.filter(Client.date_creation < datetime.combine(end + timedelta(days=1), time.min))
    if new_only:
        query = query.filter(period(Client.date_creation))
    if contact == "both":
        query = query.filter(func.trim(func.coalesce(Client.telephone, "")) != "",
                             func.trim(func.coalesce(Client.email, "")) != "")
    elif contact != "all":
        field = Client.telephone if contact.endswith("phone") else Client.email
        present = func.trim(func.coalesce(field, "")) != ""
        query = query.filter(~present if contact.startswith("no_") else present)
    if sort != "name":
        query = query.order_by({"recent": stats.c.last_date.desc().nullslast(),
                                "amount": amount.desc(), "due": due.desc(),
                                "frequency": orders.desc()}[sort])
    query = query.order_by(func.lower(Client.nom), Client.id)
    if as_query:
        return query, stats
    return query.all()


def customer_pdf(db, actor, start, end, activity, contact, sort, new_only):
    rows = customer_rows(db, actor, start, end, activity, contact, sort, new_only)
    company = db.get(Enterprise, actor_enterprise_id(actor))
    owner = company_owner(db, actor)
    design = ReportDesign(SimpleNamespace(
        societe_ou_entreprise=company.name, app_theme=company.app_theme,
        logo_entreprise=company.logo_url or owner.logo_entreprise,
    ))
    currency = company.currency or owner.devise or "XOF"
    en = language_of(actor) == "en"
    def tr(fr, english):
        return english if en else fr

    def day(value):
        return value.strftime("%d/%m/%Y") if value else "-"

    def fmt(value):
        return f"{money(value):,.2f}".replace(",", " ").removesuffix(".00")

    audience = {
        "all": tr("Tous les clients", "All customers"),
        "buyers": tr("Avec achat", "With purchases"),
        "inactive": tr("Sans achat sur la période", "No purchases in period"),
        "never": tr("Aucun achat à ce jour", "Never purchased"),
        "repeat": tr("Au moins deux achats", "At least two purchases"),
        "due": tr("Avec un reste à payer", "Outstanding balance"),
        "settled": tr("Achats soldés", "Fully paid purchases"),
    }[activity]
    filters = [audience, f"{day(start)} - {day(end)}" if start else tr("Tout l’historique", "All dates")]
    if new_only:
        filters.append(tr("Inscrits sur la période", "Registered in period"))
    if contact != "all":
        filters.append({"phone": tr("Avec téléphone", "With phone"),
                        "both": tr("Téléphone et e-mail", "Phone and email"),
                        "email": tr("Avec e-mail", "With email"),
                        "no_phone": tr("Sans téléphone", "No phone"),
                        "no_email": tr("Sans e-mail", "No email")}[contact])
    story = [design.p(tr("Rapport clients", "Customer report"), "Title"),
             design.p("  |  ".join(filters), "Heading2")]
    story.append(design.table(
        [tr("Clients retenus", "Customers"), tr("Acheteurs", "Buyers"),
         tr("Facturé TTC", "Invoiced incl. tax"), tr("Reste dû", "Outstanding")],
        [[len(rows), sum(r.orders > 0 for r in rows),
          f"{fmt(sum(money(r.amount) for r in rows))} {currency}",
          f"{fmt(sum(money(r.due) for r in rows))} {currency}"]],
        [145, 140, 210, 220]))
    story += [Spacer(1, 10), design.p(tr(
        "Ventes non annulées par date de facture. Solde actuel de ces factures au ",
        "Non-cancelled sales by invoice date. Balance of these invoices as of "
    ) + day(datetime.utcnow()) + f" ({currency}).")]
    if rows:
        story.append(design.table(
            [tr("Client", "Customer"), tr("Téléphone", "Phone"), "E-mail",
             tr("Inscription", "Registered"), tr("Achats", "Orders"),
             tr("Dernier achat", "Last purchase"), tr("Total TTC", "Invoiced"), tr("Reste dû", "Due")],
            [[r.nom, r.telephone or "-", r.email or "-", day(r.date_creation),
              r.orders, day(r.last_date), fmt(r.amount), fmt(r.due)] for r in rows],
            [129, 84, 151, 67, 48, 72, 82, 82]))
    else:
        story.append(design.p(tr("Aucun client ne correspond à ces filtres.",
                                 "No customers match these filters.")))
    buffer = BytesIO()
    design.build(buffer, story, pagesize=landscape(A4))
    return buffer
