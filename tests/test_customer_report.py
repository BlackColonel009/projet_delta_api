import unittest
from datetime import date, datetime
from io import BytesIO

from fastapi import HTTPException
from pypdf import PdfReader
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.main
from app.database import Base
from app.models.model_client import Client
from app.models.model_facture import Facture, TypeFacture
from app.models.model_paiement import Paiement
from app.models.model_user import User
from app.services.customer_report import customer_rows, customer_pdf
from app.services.enterprise_service import create_owner_foundation


class CustomerReportTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.addCleanup(self.db.close)
        self.actor = User(email="report@example.test", password_hash="test", is_main_user=True,
                          societe_ou_entreprise="Trade Care Démo", devise="XOF")
        self.db.add(self.actor)
        self.db.flush()
        _, company = create_owner_foundation(self.db, self.actor)
        self.actor.active_enterprise_id = company.id
        self.actor.active_enterprise_is_primary = True
        self.scope = dict(user_id=self.actor.id, enterprise_id=company.id)
        self.period = (date(2026, 3, 1), date(2026, 3, 31))
        self.a = self.client("Ada", telephone="+228 90 00 00 00")
        self.b = self.client("Ben", email="ben@example.test")
        self.c = self.client("Céline", date_creation=datetime(2026, 3, 1))
        self.client("Autre entreprise", enterprise_id=company.id+1)
        invoice = self.invoice(self.a, datetime(2026, 3, 31, 23, 59, 59))
        for amount in (20, 30):
            self.db.add(Paiement(facture_id=invoice.id, montant=amount, **self.scope))
        self.invoice(self.b, datetime(2026, 2, 28))
        self.invoice(self.b, datetime(2026, 4, 1))
        self.invoice(self.c, statut="annulée")
        self.invoice(self.c, type=TypeFacture.devis)
        self.invoice(self.c, type=TypeFacture.proforma)
        self.invoice(self.c, enterprise_id=company.id+1)
        self.db.commit()

    def client(self, name, **values):
        row = Client(nom=name, **{**self.scope, "date_creation": datetime(2025, 1, 1), **values})
        self.db.add(row)
        self.db.flush()
        return row

    def invoice(self, client, issued=datetime(2026, 3, 1), **values):
        row = Facture(client_id=client.id, date_creation=issued, total_ttc=100,
                      **{**self.scope, "type": TypeFacture.vente, **values})
        self.db.add(row)
        self.db.flush()
        return row

    def rows(self, activity="all", **kwargs):
        return customer_rows(self.db, self.actor, *self.period, activity=activity, **kwargs)

    def test_audiences(self):
        self.assertEqual([r.nom for r in self.rows()], ["Ada", "Ben", "Céline"])
        self.assertEqual([r.nom for r in self.rows("inactive")], ["Ben", "Céline"])
        self.assertEqual([r.nom for r in self.rows("never")], ["Céline"])
        self.assertEqual([r.nom for r in self.rows(new_only=True)], ["Céline"])
        self.assertEqual([r.nom for r in self.rows(contact="email")], ["Ben"])
        self.assertEqual([r.nom for r in self.rows("buyers", contact="phone")], ["Ada"])
        self.assertEqual(len(customer_rows(self.db, self.actor, activity="repeat")), 1)

    def test_payments_and_sort(self):
        r, = self.rows("due")
        self.assertEqual((r.nom, r.orders, r.amount, r.due), ("Ada", 1, 100, 50))
        second = self.invoice(self.b)
        self.db.add(Paiement(facture_id=second.id, montant=100, **self.scope))
        self.db.commit()
        self.assertEqual([r.nom for r in self.rows("settled")], ["Ben"])
        self.assertEqual(self.rows(sort="recent")[0].nom, "Ada")

    def test_period_validation(self):
        for bounds in [(self.period[1], self.period[0]), (self.period[0], None)]:
            with self.assertRaises(HTTPException):
                customer_rows(self.db, self.actor, *bounds)

    def test_pdf_pages(self):
        for i in range(61):
            self.client(f"Client {i:02d} - Boutique et distribution", email="contact.pro@example.test")
        self.assertEqual(len(self.rows()), 64)
        self.actor.interface_language = "en"
        pdf = customer_pdf(self.db, self.actor, *self.period, "all", "all", "name", False)
        pages = PdfReader(BytesIO(pdf.getvalue())).pages
        self.assertGreater(len(pages), 1)
        content = " ".join(page.extract_text() for page in pages)
        self.assertIn("Customer report", content)
        self.assertIn("Client 60", content)
        self.assertNotIn("Autre entreprise", content)
