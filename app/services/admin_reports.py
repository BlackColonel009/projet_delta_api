"""Read-only reporting for the active business. No writes or stock reconciliation."""
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, true, literal, union_all

from app.models.model_enterprise import Enterprise, EnterpriseMembership as Member
from app.models.model_commande import CommandeVente as Sale, CommandeAchat as Purchase
from app.models.model_facture import Facture as F, LigneFacture as Line, TypeFacture
from app.models.model_paiement import Paiement as Pay
from app.models.model_client import Client
from app.models.model_produit import Produit as Product
from app.models.model_unite_produit import UniteProduit as Unit
from app.models.model_categorie import Categorie
from app.models.model_fournisseur import Fournisseur
from app.models.model_depense import Depense
from app.models.model_purchase_note import PurchaseNote as Note
from app.models.model_assembly import Assembly, AssemblyUnit
from app.models.model_stock_arrival import StockArrival, StockArrivalLine
from app.models.model_historique_general import Historique as H
from app.models.model_rapport import Rapport
from app.models.model_user import SubUser
from app.services.enterprise_service import actor_enterprise_id, enterprise_scope_filter
from app.services.customer_report import customer_rows


class AdminReports:
    def __init__(self, db, actor, start=None, end=None, en=False):
        if (start is None) != (end is None) or (start and (start > end or end == date.max)):
            raise HTTPException(422, "Période incorrecte")
        self.db, self.actor, self.en = db, actor, en
        self.start, self.end = start, end
        self.eid = actor_enterprise_id(actor)
        company = db.get(Enterprise, self.eid)
        self.company = SimpleNamespace(societe_ou_entreprise=company.name,
            logo_entreprise=company.logo_url, app_theme=company.app_theme,
            devise=company.currency or actor.devise or 'XOF')
        self.members = and_(Member.group_id == company.group_id, Member.is_active.is_(True),
                            or_(Member.enterprise_id == self.eid, Member.scope == 'group'))
        self.valid = and_(F.type == TypeFacture.vente,
            ~func.lower(func.trim(func.coalesce(F.statut, ''))).like('annul%'),
            func.lower(func.trim(func.coalesce(F.statut, ''))).notin_(
                ['brouillon', 'devis', 'proforma', 'cancelled', 'canceled']))

    def tr(self, pair):
        return pair.split('|')[int(self.en)] if '|' in pair else pair

    def scope(self, model):
        return enterprise_scope_filter(model, self.actor)

    def period(self, col):
        if not self.start:
            return true()
        return and_(col >= datetime.combine(self.start, time.min),
                    col < datetime.combine(self.end + timedelta(days=1), time.min))

    def summary(self):
        db = self.db
        def total(col, *filters):
            return round(db.query(func.sum(col)).filter(*filters).scalar() or 0, 2)
        def orders(model, period):
            return total(model.total_ttc, model.enterprise_id == self.eid,
                         model.statut.in_(['validée', 'en_attente']), period)
        members = db.query(Member.id).filter(self.members).count() or 1
        revenue = orders(Sale, self.period(Sale.date_commande))
        previous = None
        if self.start and self.start.year > 1900:
            first = self.start - (self.end - self.start) - timedelta(days=1)
            previous = orders(Sale, and_(Sale.date_commande >= first, Sale.date_commande < self.start))
        received = db.query(func.sum(Pay.montant)).join(F, F.id == Pay.facture_id).filter(
            self.scope(F), self.scope(Pay), self.valid, self.period(Pay.date_paiement)).scalar()
        return dict(societe=self.company.societe_ou_entreprise, devise=self.company.devise,
            total_utilisateurs=members, total_subusers=members-1,
            total_produits=db.query(Product.id).filter(Product.enterprise_id == self.eid,
                Product.date_suppression.is_(None)).count(),
            chiffre_affaires=f'{revenue:.2f} {self.company.devise}', sales=revenue, previous=previous,
            invoiced=total(F.total_ttc, self.scope(F), self.valid, self.period(F.date_creation)),
            received=round(received or 0, 2),
            purchases=orders(Purchase, self.period(Purchase.date_commande)),
            expenses=total(Depense.montant, Depense.enterprise_id == self.eid, self.period(Depense.date_depense)))

    def payments(self):
        return self.db.query(Pay.facture_id.label('fid'), func.sum(Pay.montant).label('paid')).filter(
            self.scope(Pay)).group_by(Pay.facture_id).subquery()

    def matching_invoices(self, product, category):
        query = self.db.query(Line.facture_id).outerjoin(Product, and_(
            Product.id == Line.produit_id, self.scope(Product))).outerjoin(Categorie, and_(
            Categorie.id == Product.categorie_id, self.scope(Categorie))).filter(self.scope(Line))
        if product:
            query = query.filter(or_(Line.description.icontains(product, autoescape=True),
                                    Product.nom.icontains(product, autoescape=True)))
        if category:
            query = query.filter(Categorie.nom.icontains(category, autoescape=True))
        return query

    def customers(self, p):
        q, stats = customer_rows(self.db, self.actor, self.start, self.end,
            p.activity, p.contact, p.sort, p.new_only, as_query=True)
        if p.mode == 'lost':
            if not self.start:
                raise HTTPException(422, self.tr('Choisissez une période|Select a period'))
            q = q.filter(stats.c.last_date < datetime.combine(self.start, time.min))
        if p.minimum:
            q = q.filter(stats.c.lifetime >= p.minimum)
        if p.balance:
            q = q.filter(stats.c.due >= p.balance)
        if p.product or p.category:
            q = q.filter(Client.id.in_(self.db.query(F.client_id).filter(self.scope(F), self.valid,
                self.period(F.date_creation), F.id.in_(self.matching_invoices(p.product, p.category)))))
        return q.add_columns(func.coalesce(stats.c.lifetime, 0)), [
            'ID','Client|Customer','Tél.|Phone','Email','Création|Created','Achats|Orders',
            'Dernier achat|Last purchase','TTC','Reste|Due','TTC à vie|Lifetime']

    def invoices(self, p):
        buying = p.kind in ('purchases','suppliers','prices')
        party = Fournisseur if buying else Client
        key = F.fournisseur_id if buying else F.client_id
        paid = self.payments()
        received = func.coalesce(paid.c.paid, 0)
        due = F.total_ttc - received
        cancelled = or_(func.lower(F.statut).like('annul%'), F.statut.in_(['cancelled','canceled']))
        agent = func.coalesce(F.issuer_name_snapshot, SubUser.username, '-')
        q = self.db.query(F.id, party.nom, F.date_creation, agent, F.statut, F.remise_ht,
                          F.tva, F.total_ttc, received, case((cancelled,0),else_=due)).outerjoin(
            party, and_(party.id == key, self.scope(party))).outerjoin(
            SubUser, and_(SubUser.id == func.coalesce(F.issued_by_sub_user_id,F.sub_user_id),
                          SubUser.parent_user_id == self.actor.id)).outerjoin(paid, paid.c.fid == F.id).filter(
            self.scope(F), self.period(F.date_creation),
            F.type == (TypeFacture.achat if buying else TypeFacture.vente),
            func.lower(func.trim(F.statut)).notin_(['brouillon','proforma','devis']),
            cancelled if p.mode == 'cancelled' else ~cancelled)
        if p.agent:
            q = q.filter(agent.icontains(p.agent, autoescape=True))
        if p.balance:
            q = q.filter(due >= p.balance)
        if p.mode in ('paid','partial','unpaid','due','discount','vat','no_vat'):
            q = q.filter({'paid':due < .005, 'partial':and_(received > 0, due >= .005),
                'unpaid':and_(received == 0, due >= .005),'due':due >= .005,
                'discount':F.remise_ht > 0,'vat':F.tva > 0,'no_vat':F.tva == 0}[p.mode])
        if p.mode in ('30','60','90','older'):
            today = datetime.utcnow().date()
            low, high = {'30':(0,30),'60':(31,60),'90':(61,90),'older':(91,None)}[p.mode]
            q = q.filter(due >= .005, F.date_creation < today - timedelta(days=low-1))
            if high:
                q = q.filter(F.date_creation >= today - timedelta(days=high))
        if p.kind == 'prices':
            q = q.join(Line, and_(Line.facture_id == F.id,self.scope(Line)))
            if p.product:
                q = q.filter(Line.description.icontains(p.product,autoescape=True))
            return q.with_entities(F.id, party.nom, Line.description, F.date_creation,
                Line.quantite, Line.prix_unitaire).order_by(Line.description,F.date_creation.desc()), [
                'ID','Fournisseur|Supplier','Produit|Product','Date','Qté|Qty','Prix unitaire|Unit price']
        if p.product or p.category:
            q = q.filter(F.id.in_(self.matching_invoices(p.product,p.category)))
        if p.kind == 'suppliers':
            return q.with_entities(key,party.nom,func.count(F.id),func.sum(F.total_ttc),
                func.sum(case((due>0,due),else_=0))).group_by(key,party.nom).order_by(func.count(F.id).desc()), [
                'ID','Fournisseur|Supplier','Achats|Orders','TTC','Dette|Debt']
        return q.order_by(F.date_creation.desc(),F.id.desc()), [
            'ID','Fournisseur|Supplier' if buying else 'Client|Customer','Date','Agent','Statut|Status',
            'Remise HT|Discount','TVA|VAT','TTC','Payé|Paid','Reste|Due']

    def units(self):
        return self.db.query(Unit.produit_id.label('pid'),func.count(Unit.id).label('total'),
            func.sum(case((func.lower(func.trim(Unit.statut))=='disponible',1),else_=0)).label('available'),
            func.max(func.coalesce(Unit.date_modification,Unit.date_creation)).label('last')
        ).filter(Unit.enterprise_id==self.eid).group_by(Unit.produit_id).subquery()

    def stock(self,p):
        u = self.units().c
        sales = self.db.query(Line.produit_id.label('pid'),
            func.sum(case((self.period(F.date_creation),Line.quantite),else_=0)).label('sold'),
            func.max(F.date_creation).label('last')).join(F,F.id==Line.facture_id).filter(
            self.valid,self.scope(F),self.scope(Line)).group_by(Line.produit_id).subquery().c
        available = func.coalesce(u.available,Product.quantite,0)
        sold = func.coalesce(sales.sold,0)
        q = self.db.query(Product.id,Product.nom,Categorie.nom,Fournisseur.nom,available,sold,
            sales.last,available*Product.prix_achat).outerjoin(u.pid.table,u.pid==Product.id).outerjoin(
            sales.pid.table,sales.pid==Product.id).outerjoin(Categorie,and_(Product.categorie_id==Categorie.id,
            self.scope(Categorie))).outerjoin(Fournisseur,and_(Product.fournisseur_id==Fournisseur.id,
            self.scope(Fournisseur))).filter(Product.enterprise_id==self.eid,Product.date_suppression.is_(None))
        for field,value in ((Categorie.nom,p.category),(Fournisseur.nom,p.supplier)):
            if value:
                q=q.filter(field.icontains(value,autoescape=True))
        if p.arrival:
            q=q.filter(Product.id.in_(self.db.query(StockArrivalLine.product_id).join(
                StockArrival,StockArrival.id==StockArrivalLine.arrival_id).filter(
                StockArrival.enterprise_id==self.eid,StockArrivalLine.enterprise_id==self.eid,
                StockArrival.name.icontains(p.arrival,autoescape=True))))
        if p.mode=='out':
            q=q.filter(available<=0)
        elif p.mode=='low':
            q=q.filter(available.between(1,p.threshold))
        elif p.mode=='never':
            q=q.filter(sales.last.is_(None))
        elif p.mode=='idle':
            if not self.start:
                raise HTTPException(422,self.tr('Choisissez une période|Select a period'))
            cutoff=datetime.combine(self.start,time.min)
            q=q.filter(available>0,Product.date_creation<cutoff,
                or_(sales.last.is_(None),sales.last<cutoff),or_(u.last.is_(None),u.last<cutoff),
                or_(Product.date_modification.is_(None),Product.date_modification<cutoff))
        elif p.mode in ('assembled','component'):
            q=q.filter(Product.id.in_(self.db.query(Unit.produit_id).join(AssemblyUnit,
                AssemblyUnit.unit_id==Unit.id).join(Assembly,Assembly.id==AssemblyUnit.assembly_id).filter(
                Unit.enterprise_id==self.eid,Assembly.enterprise_id==self.eid,Assembly.status=='validated',
                Unit.id==Assembly.target_unit_id if p.mode=='assembled' else Unit.id!=Assembly.target_unit_id)))
        if p.mode in ('best','least'):
            q=q.order_by(sold.desc() if p.mode=='best' else sold.asc())
        return q.order_by(Product.nom, Product.id),['ID','Produit|Product','Catégorie|Category',
            'Fournisseur|Supplier','Disponible|Available','Vendus|Sold','Dernière vente|Last sale','Valeur au coût|Cost value']
    def team(self):
        sid = func.coalesce(F.issued_by_sub_user_id,F.sub_user_id,0)
        sales = self.db.query(sid.label('sid'),func.count(F.id).label('n'),
            func.sum(F.total_ttc).label('amount'),func.sum(F.remise_ht).label('discount')).filter(
            self.valid,self.scope(F),self.period(F.date_creation)).group_by(sid).subquery()
        hid=func.coalesce(H.sub_user_id,0)
        actions=self.db.query(hid.label('sid'),
            func.count(case((or_(H.action.like('Ajout produit%'),H.action.like('Clonage%')),H.id))).label('products'),
            func.count(case((H.action=='Ajout intervention',H.id))).label('jobs'),
            func.count(case((H.action=='Facture annulée',H.id))).label('cancels')).filter(
            self.scope(H),self.period(H.date_action)).group_by(hid).subquery()
        rid=func.coalesce(Rapport.sub_user_id,0)
        reports=self.db.query(rid.label('sid'),func.count(Rapport.id).label('n')).filter(
            self.scope(Rapport),self.period(Rapport.date_creation),Rapport.source=='manual').group_by(rid).subquery()
        ids=union_all(self.db.query(func.coalesce(Member.sub_user_id,0).label('sid')).filter(self.members).statement,
            *[self.db.query(t.c.sid).statement for t in (sales,actions,reports)]).subquery()
        people=self.db.query(ids.c.sid).distinct().subquery()
        name=case((people.c.sid==0,self.actor.username or self.tr('Gérant|Owner')),
                  else_=func.coalesce(SubUser.username,self.tr('Ancien membre|Former member')))
        q=self.db.query(people.c.sid,name,*[func.coalesce(v,0) for v in (
            sales.c.n,sales.c.amount,sales.c.discount,actions.c.cancels,actions.c.products,actions.c.jobs,reports.c.n
        )]).select_from(people).outerjoin(SubUser,and_(SubUser.id==people.c.sid,SubUser.parent_user_id==self.actor.id))
        for t in (sales,actions,reports):
            q=q.outerjoin(t,t.c.sid==people.c.sid)
        return q.order_by(people.c.sid),['ID','Agent','Factures|Invoices','TTC','Remise HT|Discount',
            'Annulations|Cancellations','Produits créés|Products added','Interventions créées|Jobs opened','Rapports|Reports']

    def controls(self):
        def issue(label,kind):
            return literal(self.tr(label)),literal(kind)
        missing=self.db.query(*issue('Vente sans facture active|Sale without active invoice','sale'),
            Sale.id,Client.nom,Sale.total_ttc,literal(None)).outerjoin(Client,and_(
            Sale.client_id==Client.id,self.scope(Client))).filter(Sale.enterprise_id==self.eid,
            Sale.statut.in_(['validée','en_attente']),~self.db.query(F.id).filter(
            self.scope(F),self.valid,F.commande_id==Sale.id).exists())
        u=self.units().c
        delta=self.db.query(*issue('Écart stock / QR|Stock / QR mismatch','product'),
            Product.id,Product.nom,Product.quantite,u.available).join(u.pid.table,u.pid==Product.id).filter(
            Product.enterprise_id==self.eid,Product.date_suppression.is_(None),Product.quantite!=u.available)
        orphan=self.db.query(*issue('Unité vendue sans vente active|Sold unit without active sale','product'),
            Unit.produit_id,Unit.tracabilite,literal(None),literal(None)).filter(
            Unit.enterprise_id==self.eid,Unit.statut=='vendu',~self.db.query(Sale.id).filter(
            Sale.id==Unit.commande_vente_id,Sale.enterprise_id==self.eid,Sale.statut.in_(['en_attente','validée'])).exists())
        code=func.lower(func.trim(Unit.code_barre))
        duplicates=self.db.query(code).filter(Unit.enterprise_id==self.eid,code!='',
            Unit.statut!='indisponible').group_by(code).having(func.count(Unit.id)>1)
        duplicate=self.db.query(*issue('Code-barres répété|Duplicate barcode','product'),
            Unit.produit_id,Unit.code_barre,literal(None),literal(None)).filter(
            Unit.enterprise_id==self.eid,Unit.statut!='indisponible',code.in_(duplicates))
        paid=self.payments()
        amount=func.coalesce(paid.c.paid,0)
        mismatch=self.db.query(*issue('Paiement à vérifier|Check payment','invoice'),F.id,
            F.statut,F.total_ttc,amount).outerjoin(paid,paid.c.fid==F.id).filter(
            self.scope(F),F.type.in_([TypeFacture.vente,TypeFacture.achat]),
            or_(amount>F.total_ttc+.01,amount<0,and_(F.statut.in_(['payée','soldée']),amount<F.total_ttc-.01),
                and_(F.statut.in_(['non payée','partielle','en attente']),amount>0,amount>=F.total_ttc-.01),
                and_(F.statut=='annulée',amount>0)))
        return missing.union_all(delta,orphan,duplicate,mismatch).order_by(Sale.id),[
            'Contrôle|Check','Type','ID','Référence|Reference','Déclaré|Declared','Observé|Observed']

    def table(self,p):
        if p.kind=='customers':
            return self.customers(p)
        if p.kind=='stock':
            return self.stock(p)
        if p.kind=='controls':
            return self.controls()
        if p.kind=='team':
            return self.team()
        if p.kind=='expenses':
            return self.db.query(Depense.id,Depense.libelle,Depense.categorie,Depense.date_depense,
                Depense.montant).filter(Depense.enterprise_id==self.eid,self.period(Depense.date_depense)
                ).order_by(Depense.date_depense.desc()),['ID','Libellé|Description','Catégorie|Category','Date','Montant|Amount']
        if p.kind=='notes':
            return self.db.query(Note.id,Note.product_name,Note.supplier_name,Note.quantity,Note.ordered_at
                ).filter(Note.enterprise_id==self.eid,Note.stock_added_at.is_(None),
                self.period(Note.ordered_at)).order_by(Note.ordered_at.desc()),[
                'ID','Produit|Product','Fournisseur|Supplier','Quantité|Quantity','Date']
        return self.invoices(p)
