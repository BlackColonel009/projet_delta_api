from datetime import date, datetime
from io import BytesIO
from unittest import TestCase

from fastapi import HTTPException
from pypdf import PdfReader

from tests import test_customer_report as fixtures
from app.models.model_depense import Depense
from app.models.model_facture import TypeFacture
from app.models.model_paiement import Paiement
from app.routes.caisse import COLUMNS, cash_pdf, get_cash, journal


class CashTest(TestCase):
    client = fixtures.CustomerReportTests.client
    invoice = fixtures.CustomerReportTests.invoice

    def setUp(self):
        fixtures.CustomerReportTests.setUp(self)
        self.day = date(2026, 3, 10)
        self.at = datetime(2026, 3, 10, 12)
        self.invoice(self.a, self.at)
        self.old = self.invoice(self.b)
        self.pay(self.old, 50)
        self.pay(self.invoice(self.a, type=TypeFacture.achat), 15)
        self.pay(self.invoice(self.c, statut='annulée'), 300)
        self.pay(self.invoice(self.c, type=TypeFacture.devis), 500)
        self.pay(self.old, 900, enterprise_id=self.scope['enterprise_id'] + 1)
        self.pay(self.old, 30, date_paiement=datetime(2026,3,11))
        self.db.add(Depense(**self.scope, montant=5, libelle='Taxi',
                            categorie='Transport', date_depense=datetime(2026,3,10,23,59,59)))
        self.db.flush()

    def pay(self, bill, amount, **kw):
        self.db.add(Paiement(facture_id=bill.id, montant=amount,
                    **{**self.scope, 'date_paiement':self.at, **kw}))

    def test_day(self):
        company, data = journal(self.db, self.actor, self.day)
        self.assertEqual(data['totals'], dict(sale=100, receipt=50, supplier=15, expense=5, net=30))
        self.assertEqual(data['count'], 4)
        company.timezone = 'Africa/Lagos'
        _, result = journal(self.db, self.actor, self.day)
        self.assertEqual(result['totals']['expense'], 0)

    def test_full_pdf_and_filters(self):
        for _ in range(44):
            self.pay(self.old, 1)
        data = get_cash(self.day, 'receipt', 'espèces', 0, self.db, self.actor)
        self.assertEqual((data['count'], len(data['rows'])), (45,40))
        company, data = journal(self.db, self.actor, self.day, 'receipt')
        self.assertEqual(data['totals']['net'],74)
        pdf = cash_pdf(company, data, ['time','label','receipt'], False)
        pages = PdfReader(BytesIO(pdf)).pages
        content = ' '.join(page.extract_text() for page in pages)
        self.assertEqual(content.count('Ben'),45)
        self.assertNotIn('Référence', content)
        self.assertNotIn('Taxi', content)
        for bad in ([], ['amount'], ['time','time']):
            with self.assertRaises(HTTPException):
                cash_pdf(company, data, bad, True)
        self.assertTrue(cash_pdf(company, data, list(COLUMNS), True).startswith(b'%PDF'))
