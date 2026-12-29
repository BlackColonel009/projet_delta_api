import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.main
from app.database import Base
from app.models.model_user import User
from app.models.model_categorie import Categorie
from app.models.model_facture import Facture, LigneFacture
from app.models.model_historique_general import Historique
from app.routes import commande as sales
from app.services.enterprise_service import create_owner_foundation


class SaleStockTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine, autoflush=False)()
        self.addCleanup(self.db.close)
        owner = User(email="sale@example.test", password_hash="test", is_main_user=True)
        self.db.add(owner)
        self.db.flush()
        _, company = create_owner_foundation(self.db, owner)
        self.actor = SimpleNamespace(id=owner.id, is_main_user=True, tva=0,
                                     devise="XOF", active_enterprise_id=company.id)
        scope = dict(user_id=owner.id, enterprise_id=company.id)
        self.client = sales.Client(nom="Client", **scope)
        category = Categorie(nom="PC", **scope)
        self.db.add_all([self.client, category])
        self.db.flush()
        self.product = sales.Produit(nom="PC", prix_achat=1, prix_vente=2,
            quantite=0, categorie_id=category.id, **scope)
        self.db.add(self.product)
        self.db.commit()
        for name, result in {
            "enforce_invoice_quota": None,
            "resolve_subscription_access": SimpleNamespace(has_feature=lambda _: False),
        }.items():
            mock = patch.object(sales, name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)

    def unit(self, code="A", status="disponible"):
        row = sales.UniteProduit(produit_id=self.product.id, code_barre=code,
            tracabilite="QR-" + code, statut=status, enterprise_id=self.product.enterprise_id)
        self.db.add(row)
        self.db.commit()
        return row

    def sell(self, codes=(), lines=1, status="en_attente"):
        line = dict(produit_id=self.product.id, quantite=len(codes) or 1, codes=list(codes))
        data = sales.CommandeVenteCreate(client_id=self.client.id, tva_appliquee=False,
                                         statut=status, lignes=[line] * lines)
        return sales.create_commande_vente(data, self.db, self.actor)["low_stock"]

    def test_last_scan_and_no_resale(self):
        unit = self.unit()
        self.assertEqual(self.sell(["A"])[0]["disponible"], 0)
        self.assertEqual(unit.statut, "en cours")
        self.assertEqual(self.product.quantite, 0)
        invoice = self.db.query(Facture).one()
        self.assertEqual(invoice.commande_id, unit.commande_vente_id)
        self.assertEqual(invoice.lignes[0].produit_id, self.product.id)
        with self.assertRaises(HTTPException):
            self.sell()

    def test_failure_after_invoice_flush_rolls_back_everything(self):
        self.product.quantite = 1
        unit = self.unit()
        generate = sales.generate_facture_from_commande

        def fail(*args, **kwargs):
            generate(*args, **kwargs)
            self.assertEqual(self.db.query(LigneFacture).count(), 1)
            raise RuntimeError("invoice failure")

        access = SimpleNamespace(has_feature=lambda _: True)
        with patch.object(sales, "resolve_subscription_access", return_value=access), \
                patch.object(sales, "generate_facture_from_commande", side_effect=fail), \
                self.assertRaisesRegex(RuntimeError, "invoice failure"):
            self.sell(["A"])
        for model in (sales.CommandeVente, sales.LigneCommandeVente, Facture,
                      LigneFacture, Historique, sales.ClientFollowup, sales.ClientProduit):
            self.assertEqual(self.db.query(model).count(), 0, model.__name__)
        self.assertEqual(self.product.quantite, 1)
        self.assertIsNone(unit.commande_vente_id)
        self.assertEqual(unit.statut, "disponible")

    def test_legacy_without_units(self):
        self.product.quantite = 1
        self.db.commit()
        self.assertEqual(self.sell()[0]["disponible"], 0)
        self.assertEqual(self.product.quantite, 0)

    def test_threshold_and_grouping(self):
        for code in "ABCD":
            self.unit(code)
        self.assertEqual(self.sell(), [])
        self.assertEqual(self.product.quantite, 3)
        self.assertEqual(self.sell()[0]["disponible"], 2)
        self.assertEqual([r["disponible"] for r in self.sell(lines=2)], [0])

    def test_estimates_do_not_reserve(self):
        unit = self.unit()
        for status in ("devis", "proforma"):
            self.assertEqual(self.sell(status=status), [])
        self.assertEqual(unit.statut, "disponible")

    def test_no_fallback_for_sold_stock(self):
        self.product.quantite = 1
        self.unit(status="vendu")
        with self.assertRaises(HTTPException):
            self.sell()

    def test_qr_and_barcode_same_unit(self):
        self.unit()
        self.unit("B")
        with self.assertRaises(HTTPException):
            self.sell(["A", "QR-A"])
