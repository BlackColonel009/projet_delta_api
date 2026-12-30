from io import BytesIO
from zipfile import ZipFile
from unittest import TestCase
from datetime import datetime
from pypdf import PdfReader
from fastapi import HTTPException
from tests.test_customer_report import CustomerReportTests
from app.routes.admin_exports import export_admin, Filters, TITLES
from app.models.model_commande import CommandeVente
from app.models.model_produit import Produit
from app.models.model_unite_produit import UniteProduit
from app.routes.entreprise import get_entreprise_info_complete
from app.services.admin_reports import AdminReports


class AdminTest(TestCase):
    setUp = CustomerReportTests.setUp
    client = CustomerReportTests.client
    invoice = CustomerReportTests.invoice

    def report(self, kind, output='preview', **kw):
        return export_admin(Filters(kind, **kw), *self.period, False, output, 0, self.db, self.actor)

    def test_tables(self):
        for kind in TITLES:
            with self.subTest(kind=kind):
                self.report(kind)
                self.report(kind, search='Ada')
        self.assertEqual(self.report('customers',mode='lost')['count'],1)
        self.assertEqual(self.report('sales')['total'],100)
        self.assertEqual(self.report('customers',balance=40)['rows'][0][1],'Ada')
        self.assertEqual(self.report('customers',mode='lost')['rows'][0][6],'28/02/2026')

    def test_orders(self):
        for status in ['validée','annulée','devis','proforma','en_attente']:
            self.db.add(CommandeVente(**self.scope,client_id=self.a.id,total_ttc=70,
                date_commande=datetime(2026,3,31,23,59), statut=status))
        self.db.flush()
        self.assertEqual(AdminReports(self.db,self.actor,*self.period).summary()['sales'],140)
        self.assertEqual(self.report('controls')['count'],2)
        self.actor.is_main_user=False
        with self.assertRaises(HTTPException):
            self.report('controls')

    def test_files(self):
        self.client('=1+1')
        self.db.flush()
        data=self.report('customers','xlsx').body
        xml=ZipFile(BytesIO(data)).read('xl/worksheets/sheet1.xml')
        self.assertIn(b'=1+1',xml)
        self.assertNotIn(b'<f>',xml)
        data=self.report('customers','pdf').body
        self.assertIn('Ada', PdfReader(BytesIO(data)).pages[0].extract_text())

    def test_full_selection(self):
        for i in range(65):
            self.client(f'Boutique {i:02d}')
        self.db.flush()
        page = self.report('customers', search='Boutique')
        self.assertEqual((len(page['rows']), page['count']), (30,65))
        self.assertEqual(self.report('customers', search='Boutique 64')['count'],1)
        pdf = self.report('customers','pdf', search='Boutique').body
        self.assertIn('Boutique 64', PdfReader(BytesIO(pdf)).pages[-1].extract_text())

    def test_stock_snapshot_and_controls(self):
        product = Produit(**self.scope,nom='Portable',categorie_id=1,prix_achat=50,prix_vente=70,quantite=0)
        self.db.add(product)
        self.db.flush()
        for i,status in enumerate(['disponible','vendu']):
            self.db.add(UniteProduit(enterprise_id=self.scope['enterprise_id'],produit_id=product.id,
                tracabilite=f'QR{i}',code_barre='test' if i else 'TEST',statut=status))
        self.db.flush()
        self.assertEqual(self.report('stock',mode='low')['total'],50)
        self.assertEqual(self.report('stock',mode='out')['count'],0)
        self.assertEqual(self.report('controls')['count'],4)
        self.assertEqual(get_entreprise_info_complete(self.db,self.actor)['total_produits'],1)
        self.assertEqual(product.quantite,0)
