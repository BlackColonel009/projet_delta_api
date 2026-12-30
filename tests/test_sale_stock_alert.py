import asyncio
from contextlib import chdir
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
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
from app.models.model_paiement import Paiement
from app.routes import facture, paiement, produit, unite_produit
from app.schemas.paiement_schema import PaiementCreate
from app.services.media_transaction import commit_image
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

    def pay(self, amount):
        invoice = self.db.query(Facture).one()
        data = PaiementCreate(facture_id=invoice.id, montant=amount)
        return asyncio.run(paiement.create_paiement(data, self.db, self.actor))

    def test_partial_reopening_reserves_unit_and_cancellation_releases_once(self):
        unit = self.unit()
        self.sell()
        self.pay(1)
        self.pay(1)
        self.assertEqual(unit.statut, "vendu")
        invoice = self.db.query(Facture).one()
        paiement.delete_paiement(self.db.query(Paiement).first().id, self.db, self.actor)
        self.assertEqual(invoice.statut, "partielle")
        self.assertEqual(invoice.commande.statut, "en_attente")
        self.assertEqual(unit.statut, "en cours")
        self.assertEqual(self.product.quantite, 0)
        paiement.delete_paiement(self.db.query(Paiement).one().id, self.db, self.actor)
        facture.annuler_facture(invoice.id, self.db, self.actor)
        self.assertIsNone(unit.commande_vente_id)
        self.assertEqual(self.product.quantite, 1)
        with self.assertRaises(HTTPException):
            facture.annuler_facture(invoice.id, self.db, self.actor)

    def test_payment_and_cancellation_do_not_commit_before_log(self):
        unit = self.unit()
        self.sell()
        invoice = self.db.query(Facture).one()
        for module, operation in (
            (paiement, lambda: self.pay(2)),
            (facture, lambda: facture.annuler_facture(invoice.id, self.db, self.actor)),
        ):
            with patch.object(module, "log_action", side_effect=RuntimeError("log failed")), \
                    self.assertRaisesRegex(RuntimeError, "log failed"):
                operation()
            self.db.rollback()
            self.assertEqual(self.db.query(Paiement).count(), 0)
            self.assertEqual(invoice.statut, "en attente")
            self.assertEqual(invoice.commande.statut, "en_attente")
            self.assertEqual(unit.statut, "en cours")
            self.assertEqual(self.product.quantite, 0)

    def test_unit_removal_rolls_back_with_counter(self):
        self.product.quantite = 1
        unit = self.unit()
        with patch.object(unite_produit, "log_action", side_effect=RuntimeError("log failed")), \
                self.assertRaisesRegex(RuntimeError, "log failed"):
            unite_produit.delete_unite_produit(unit.id, self.db, self.actor)
        self.db.rollback()
        self.assertEqual(unit.statut, "disponible")
        self.assertEqual(self.product.quantite, 1)

    def test_failed_image_replacement_keeps_original_and_shared_images(self):
        with TemporaryDirectory() as directory, chdir(directory):
            old = Path("upload/produits/original.png")
            old.parent.mkdir(parents=True)
            old.write_bytes(b"original")
            self.product.image_url = "/static/produits/original.png"
            self.db.commit()
            def replace():
                upload = SimpleNamespace(filename="photo.png", file=BytesIO(b"replacement"))
                return commit_image(self.db, self.product, "produits", upload)

            with patch.object(self.db, "commit", side_effect=RuntimeError("failed")), \
                    self.assertRaises(RuntimeError):
                replace()
            self.assertEqual(list(old.parent.iterdir()), [old])
            self.assertEqual(self.product.image_url, "/static/produits/original.png")
            copy = sales.Produit(nom="Copie", prix_achat=1, prix_vente=2, quantite=0,
                categorie_id=self.product.categorie_id, user_id=self.actor.id,
                enterprise_id=self.product.enterprise_id, image_url=self.product.image_url)
            self.db.add(copy)
            self.db.commit()
            url = replace()
            self.assertEqual(old.read_bytes(), b"original")
            self.assertEqual(self.product.image_url, url)
            self.assertEqual((old.parent / Path(url).name).read_bytes(), b"replacement")

    def test_protected_product_and_legacy_validation(self):
        unit = self.unit()
        self.sell()
        for state in ("en cours", "vendu"):
            self.assertEqual(unit.statut, state)
            with self.assertRaises(HTTPException) as denied:
                produit.delete_produit(self.product.id, self.db, self.actor)
            self.assertEqual(denied.exception.status_code, 409)
            self.db.rollback()
            if state == "en cours":
                self.pay(2)
        invoice = self.db.query(Facture).one()
        unit.statut = "en cours"
        self.db.commit()
        other = self.unit("B", status="en cours")
        facture.valider_unites_apres_paiement(invoice.id, self.db, self.actor)
        self.assertEqual(unit.statut, "vendu")
        self.assertEqual(other.statut, "en cours")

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
