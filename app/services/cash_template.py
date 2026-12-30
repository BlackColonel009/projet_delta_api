"""Print-only A4 daily worksheets. Each copy is a complete two-page set."""
from io import BytesIO
from types import SimpleNamespace

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen.canvas import Canvas
from app.services.report_design import ReportDesign


def cash_template(company, copies=1, en=False, *, sample_logo=None):
    def tr(fr, eng):
        return eng if en else fr

    style = ReportDesign(SimpleNamespace(societe_ou_entreprise=company.name,
        app_theme=company.app_theme, logo_entreprise=company.logo_url))
    logo = style.logo()
    stream = BytesIO()
    w, h = landscape(A4)
    c = Canvas(stream, pagesize=(w,h))
    c.setTitle(tr("Canevas de caisse", "Cash worksheets") + " - " + company.name)
    c.setAuthor("Trade Care")
    x, width = 30, w-60
    ink, muted, rule = map(HexColor, ("#222436","#50556B","#868EA1"))
    accent = style.dark

    def text(left, top, value, size=9, color=ink, bold=False, limit=None):
        face = "Helvetica-Bold" if bold else "Helvetica"
        value = " ".join(str(value).split())
        if limit and c.stringWidth(value,face,size)>limit:
            while value and c.stringWidth(value+"...",face,size)>limit:
                value=value[:-1]
            value+="..."
        c.setFont(face,size)
        c.setFillColor(color)
        c.drawString(left,h-top,value)

    def line(left,top,right,bottom):
        c.setStrokeColor(rule)
        c.setLineWidth(.6)
        c.line(left,h-top,right,h-bottom)

    def box(left,top,length,height,color):
        c.setFillColor(color)
        c.rect(left,h-top-height,length,height,stroke=0,fill=1)

    contacts="   /   ".join(v for v in (company.address,company.phone,company.email) if v)
    for copy in range(1,copies+1):
        for expense in (False,True):
            title = (tr("Registre des dépenses","Expense register") if expense else
                     tr("Registre des encaissements","Receipts register"))
            left=x
            if sample_logo:
                c.drawImage(str(sample_logo),x,h-56,35,35,preserveAspectRatio=True,mask="auto")
                left+=45
            elif logo:
                img=logo[0]
                ratio=35/max(img.drawWidth,img.drawHeight)
                img.drawWidth*=ratio
                img.drawHeight*=ratio
                img.drawOn(c,x,h-39-img.drawHeight/2)
                left+=45
            else:
                box(x,22,4,32,style.primary)
                left+=14
            text(left,35,company.name,14,accent,True,440)
            text(left,50,contacts,8,muted,False,458)
            text(w-263,31,tr("JOURNÉE DU","BUSINESS DATE"),8,accent,True)
            text(w-263,51,"____ / ____ / ________",11)
            text(w-125,31,tr("DEVISE","CURRENCY"),8,accent,True)
            text(w-125,51,company.currency or "XOF",11,ink,True,90)
            line(x,65,w-x,65)
            text(x,93,title,21,ink,True)
            text(w-322,91,tr("Responsable de caisse","Cashier"),9,muted,True)
            line(w-210,94,w-x,94)
            if expense:
                headers=[tr("N° facture de référence","Invoice reference"),
                         tr("Désignation de la dépense","Expense description"),
                         tr("Total dépensé","Amount spent")]
                sizes=[157,width-306,149]
                n=10
            else:
                headers=[tr("N° facture","Invoice no."),tr("Date et heure","Date and time"),
                         tr("Désignation","Description"),tr("Prix unitaire","Unit price"),
                         tr("Prix total","Total price"),tr("Nom du client","Customer name"),
                         tr("Encaissé par","Received by")]
                sizes=[73,99,width-598,83,92,135,116]
                n=16
            box(x,110,width,24,accent)
            end=134+24*n
            pos=x
            for label,length in zip(headers,sizes):
                text(pos+7,126,label,9,white,True)
                line(pos,134,pos,end)
                pos+=length
            line(w-x,134,w-x,end)
            for i in range(n):
                top=134+24*(i+1)
                line(x,top,w-x,top)
            box(x,end,width-sizes[-1 if expense else 4],26,style.soft)
            text(x+10,end+17,tr("Total des dépenses","Total expenses") if expense else
                 tr("Total des encaissements","Total receipts"),10,accent,True)
            for edge in [x,w-x-sizes[-1 if expense else 4],w-x]:
                line(edge,end,edge,end+26)
            line(x,end+26,w-x,end+26)
            if expense:
                text(x,426,tr("Clôture journalière","Daily closing"),14,accent,True)
                text(x+198,425,tr("Solde théorique = fond initial + encaissements - dépenses",
                                  "Expected balance = opening float + receipts - expenses"),9,muted)
                names=[tr("Fond de caisse initial","Opening float"),tr("Total encaissé","Receipts"),
                       tr("Total dépensé","Expenses"),tr("Solde théorique","Expected balance"),
                       tr("Montant compté","Counted balance"),tr("Écart (compté - théorique)","Variance (counted - expected)")]
                for i,name in enumerate(names):
                    a=x+i*width/6
                    box(a,438,width/6,19,style.soft)
                    text(a+5,451,name,8,accent,True)
                    line(a,438,a,484)
                line(w-x,438,w-x,484)
                line(x,484,w-x,484)
                for a,label in [(x,tr("Signature du caissier","Cashier signature")),
                                (x+width/2+10,tr("Visa du responsable","Manager signature"))]:
                    text(a,505,label,9,muted,True)
                    line(a,550,a+width/2-10,550)
            text(x,573,"TRADE CARE   /   "+tr("CAISSE","CASH"),8,accent,True)
            text(x+180,573,tr("Feuille de saisie manuelle","Manual entry worksheet"),8,muted)
            text(w-195,573,f"{tr('Jeu','Set')} {copy}/{copies}     /     Page {2 if expense else 1} sur 2".replace(" sur "," of " if en else " sur "),8,muted)
            c.showPage()
    c.save()
    return stream.getvalue()
