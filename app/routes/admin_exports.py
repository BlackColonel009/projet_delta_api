from datetime import date, datetime
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import Spacer
from sqlalchemy import String, cast, or_, func
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.admin_reports import AdminReports
from app.services.customer_report import Activity, Contact, Sorting
from app.services.report_design import ReportDesign
from app.utils.permissions import check_role

router = APIRouter()
TITLES = {
    'customers':'Clients|Customers', 'sales':'Factures de vente|Sales invoices',
    'purchases':'Factures d’achat|Purchase invoices','stock':'État du stock|Inventory',
    'team':'Activité des collaborateurs|Team activity','controls':'Anomalies à vérifier|Checks',
    'expenses':'Dépenses|Expenses','suppliers':'Achats par fournisseur|Supplier totals',
    'prices':'Prix d’achat|Purchase prices','notes':'Notes hors stock|Pending purchase notes',
}


class Filters:
    def __init__(self, kind: str, mode: str = 'all', activity: Activity = 'all',
                 contact: Contact = 'all', sort: Sorting = 'name', new_only: bool = False,
                 minimum: float = 0, balance: float = 0, threshold: int = 2,
                 product: str = '', category: str = '', supplier: str = '',
                 arrival: str = '', agent: str = '', search: str = ''):
        if kind not in TITLES or not (0 <= minimum <= 1e16 and 0 <= balance <= 1e16 and 1 <= threshold <= 1000000):
            raise HTTPException(422, 'Invalid report filter')
        self.kind, self.mode, self.activity = kind, mode, activity
        self.contact, self.sort, self.new_only = contact, sort, new_only
        self.minimum, self.balance, self.threshold = minimum, balance, threshold
        self.product, self.category, self.supplier = product, category, supplier
        self.arrival, self.agent, self.search = arrival, agent, search


def excel(title, subtitle, headers, rows):
    from xlsxwriter import Workbook
    output = BytesIO()
    with Workbook(output, {'constant_memory':True,'strings_to_formulas':False,
                           'strings_to_urls':False,'default_date_format':'dd/mm/yyyy'}) as book:
        sheet = book.add_worksheet('Trade Care')
        heading = book.add_format({'bold': True, 'font_color':'white','bg_color':'#552580'})
        sheet.merge_range(0,0,0,len(headers)-1,title,heading)
        sheet.merge_range(1,0,1,len(headers)-1,subtitle)
        sheet.set_row(0,25)
        sheet.set_column(0,len(headers)-1,21)
        sheet.set_column(1,2,32)
        sheet.freeze_panes(3,1)
        sheet.write_row(2,0,headers,heading)
        last = 2
        for last,row in enumerate(rows,3):
            if last >= 1048576:
                raise HTTPException(422,'Excel: sélectionnez une période plus courte.')
            sheet.write_row(last,0,list(row))
        sheet.autofilter(2,0,max(3,last),len(headers)-1)
    return output.getvalue()


def display(v):
    if isinstance(v,date):
        return v.strftime('%d/%m/%Y')
    if isinstance(v,float):
        return f'{v:,.2f}'.replace(',',' ').removesuffix('.00')
    return '-' if v is None else str(v)


def pdf(report,title,subtitle,headers,rows):
    design = ReportDesign(report.company)
    output = BytesIO()
    widths = [32, 88, 91, 113, 68, 43, 74, 66, 66, 79] if len(headers)==10 and headers[3]=='Email' else [720/len(headers)]*len(headers)
    table = design.table(headers,[[display(v) for v in row] for row in rows], widths)
    table.splitInRow = 1
    design.build(output,[design.p(title,'Title'),design.p(subtitle),Spacer(1,12),table],landscape(A4))
    return output.getvalue()


@router.get('/admin')
def export_admin(p: Filters = Depends(), date_debut: date | None = None,
                 date_fin: date | None = None, en: bool = False,
                 output: Literal['preview','pdf','xlsx']='preview',
                 offset: int = Query(0,ge=0), db: Session = Depends(get_db),
                 actor=Depends(check_role([]))):
    if not actor.is_main_user:
        raise HTTPException(403,'Compte principal requis')
    report = AdminReports(db,actor,date_debut,date_fin,en)
    q, labels = report.table(p)
    headers = [report.tr(label) for label in labels]
    if p.search:
        sub = q.subquery()
        # Search only visible columns; preserve the query's order and grouping.
        q = db.query(*sub.c).filter(or_(*(cast(col,String).icontains(p.search,autoescape=True) for col in sub.c)))
    title = report.tr(TITLES[p.kind])
    period = f'{display(date_debut)} - {display(date_fin)}' if date_debut else report.tr('Tout l’historique|All dates')
    if p.kind=='controls':
        period = report.tr('Situation actuelle|Current status')
    if p.kind=='stock':
        period = report.tr('Stock actuel, ventes : |Current stock, sales: ')+period
    subtitle = f'{report.company.societe_ou_entreprise} - {period} - {report.company.devise}'
    if output=='preview':
        sub = q.order_by(None).subquery()
        index = {'customers':7,'stock':7,'sales':7,'purchases':7,'expenses':4,'team':3,'suppliers':3}.get(p.kind)
        total = func.sum(list(sub.c)[index]) if index is not None else func.count()
        count,value = db.query(func.count(),total).select_from(sub).one()
        return dict(headers=headers, count=count, total=round(value or 0,2) if index is not None else None,
                    total_label=headers[index] if index is not None else None, subtitle=subtitle,
                    rows=[[display(v) for v in row] for row in q.offset(offset).limit(30)])
    rows = q.yield_per(500)
    if output=='xlsx':
        data = excel(title,subtitle,headers,rows)
        mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    else:
        data = pdf(report,title,subtitle,headers,rows)
        mime = 'application/pdf'
    return Response(data,media_type=mime,headers={'Content-Disposition':f'attachment; filename="{p.kind}.{output}"'})
