from io import BytesIO
from unittest import TestCase
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from pypdf import PdfReader
from sqlalchemy import create_engine, inspect
from tests import test_caisse as fixture
from app.routes.caisse import journal, source_detail, blank_cash
from app.routes.depense import create_depense, funding_sources, delete_depense
from app.routes.paiement import delete_paiement
from app.routes.facture import annuler_facture
from app.schemas.depense_schema import DepenseCreate
from app.models.model_paiement import Paiement


class SourceTests(TestCase):
    setUp = fixture.CashTest.setUp
    pay = fixture.CashTest.pay
    client = fixture.CashTest.client
    invoice = fixture.CashTest.invoice

    def add(self,amount,**kw):
        return create_depense(DepenseCreate(libelle="Livraison",montant=amount,**kw), self.db,self.actor)

    def test_payment(self):
        p, = funding_sources(self.day,self.db,self.actor)["payments"]
        pid = p["id"]
        self.assertEqual(p["remaining"],50)
        self.assertEqual(self.add(35,payment_id=pid).payment_id,pid)
        self.assertEqual(source_detail("payment",pid,self.db,self.actor)["remaining"],15)
        with self.assertRaises(HTTPException):
            self.add(16,payment_id=pid)
        with self.assertRaises(HTTPException):
            delete_paiement(pid,self.db,self.actor)
        with self.assertRaises(HTTPException):
            annuler_facture(self.old.id,self.db,self.actor)
        foreign = self.db.query(Paiement).filter_by(montant=900).one()
        with self.assertRaises(HTTPException):
            self.add(1,payment_id=foreign.id)

    def test_envelope(self):
        e=self.add(10,envelope_name="Livraison",envelope_amount=25)
        eid=e.envelope_id
        self.add(15,envelope_id=eid)
        self.assertEqual(source_detail("envelope",eid,self.db,self.actor)["remaining"],0)
        with self.assertRaises(HTTPException):
            self.add(1,envelope_id=eid)
        _,data=journal(self.db,self.actor)
        self.assertEqual(data['totals']['expense'],25)
        delete_depense(e.id,self.db,self.actor)
        self.assertEqual(source_detail("envelope",eid,self.db,self.actor)["remaining"],10)

    def test_print(self):
        pages=PdfReader(BytesIO(blank_cash(2,False,self.db,self.actor).body)).pages
        self.assertEqual(len(pages),4)
        self.assertTrue(all(p.mediabox.width>p.mediabox.height for p in pages))
        self.assertIn('Encaissé par',pages[0].extract_text())
        self.assertIn('Clôture',pages[1].extract_text())
        self.assertNotIn('Livraison',pages[1].extract_text())


class Migration(TestCase):
    def test_upgrade(self):
        from importlib.util import spec_from_file_location,module_from_spec
        from pathlib import Path
        path=Path(__file__).resolve().parents[1]/'alembic/versions/a5e9f301b2c4_cash_sources.py'
        spec=spec_from_file_location('migration',path)
        migration=module_from_spec(spec)
        spec.loader.exec_module(migration)
        with create_engine('sqlite://').begin() as db:
            for table in ('enterprises','depenses','paiements'):
                db.exec_driver_sql(f'CREATE TABLE {table} (id INTEGER PRIMARY KEY)')
            db.exec_driver_sql('INSERT INTO depenses VALUES (1)')
            migration.op=Operations(MigrationContext.configure(db))
            migration.upgrade()
            self.assertEqual(db.exec_driver_sql('SELECT payment_id,envelope_id FROM depenses').one(),(None,None))
            migration.downgrade()
            self.assertFalse(inspect(db).has_table('cash_envelopes'))
