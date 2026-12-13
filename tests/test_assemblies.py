import unittest
from types import SimpleNamespace
from pydantic import ValidationError
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.main  # register existing models
from app.database import Base
from app.models.model_user import User
from app.models.model_categorie import Categorie
from app.models.model_produit import Produit
from app.models.model_unite_produit import UniteProduit
from app.models.model_assembly import Assembly
from app.services.enterprise_service import create_owner_foundation
from app.services.assembly_service import ensure_product_not_assembled, ensure_units_transferable
from app.services.unit_reassignment_service import attach_reusable_unit, sellable_product_quantity
from app.routes.assembly import AssemblyDraftCreate, create_draft, validate, cancel, detail, list_drafts, search_units


class AssemblyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        owner = User(email='assembly@example.test', password_hash='test', is_main_user=True)
        self.db.add(owner)
        self.db.flush()
        _, enterprise = create_owner_foundation(self.db, owner)
        self.enterprise_id = enterprise.id
        self.actor = SimpleNamespace(id=owner.id, is_main_user=True, username='Agent test', email=owner.email,
            active_enterprise_id=enterprise.id)
        category = Categorie(nom='Hardware', user_id=owner.id, enterprise_id=enterprise.id)
        self.db.add(category)
        self.db.flush()
        self.pc = Produit(nom='PC test', prix_achat=10, prix_vente=20, quantite=1, categorie_id=category.id, enterprise_id=enterprise.id, user_id=owner.id)
        self.ram = Produit(nom='RAM test', prix_achat=2, prix_vente=4, quantite=1, categorie_id=category.id, enterprise_id=enterprise.id, user_id=owner.id)
        self.db.add_all([self.pc, self.ram])
        self.db.flush()
        self.target = UniteProduit(produit_id=self.pc.id, enterprise_id=enterprise.id, code_barre='PC001', tracabilite='QR-PC001', statut='disponible')
        self.component = UniteProduit(produit_id=self.ram.id, enterprise_id=enterprise.id, code_barre='RAM001', tracabilite='QR-RAM001', statut='disponible')
        self.db.add_all([self.target, self.component])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def draft(self):
        return create_draft(AssemblyDraftCreate(target_unit_id=self.target.id, component_unit_ids=[self.component.id]), self.db, self.actor)['id']

    def test_schema(self):
        for ids in ([], [self.target.id], [self.component.id] * 2, [0], [-1]):
            with self.assertRaises(ValidationError):
                AssemblyDraftCreate(target_unit_id=self.target.id, component_unit_ids=ids)

    def test_only_drafts_can_be_deleted(self):
        from app.routes.assembly import delete_draft
        aid = self.draft()
        delete_draft(aid, self.db, self.actor)
        self.assertIsNone(self.db.get(Assembly, aid))
        aid = self.draft()
        validate(aid, self.db, self.actor)
        with self.assertRaises(HTTPException) as error:
            delete_draft(aid, self.db, self.actor)
        self.assertEqual(error.exception.status_code, 409)
        self.db.rollback()

    def test_english_validation_and_error_messages(self):
        from app.routes.assembly import draft_payload
        self.actor.interface_language = 'en'
        with self.assertRaises(HTTPException) as error:
            draft_payload({'target_unit_id': self.target.id, 'component_unit_ids': [self.target.id]}, self.actor)
        self.assertEqual(error.exception.detail, 'A unit cannot be its own component')
        with self.assertRaises(HTTPException) as error:
            search_units('!!!', 0, 30, self.db, self.actor)
        self.assertEqual(error.exception.detail, 'Invalid search')
        with self.assertRaises(HTTPException) as error:
            detail(999999, self.db, self.actor)
        self.assertEqual(error.exception.detail, 'Assembly not found')
        aid = self.draft()
        validate(aid, self.db, self.actor)
        self.target.statut = 'vendu'
        self.db.commit()
        with self.assertRaises(HTTPException) as error:
            cancel(aid, self.db, self.actor)
        self.assertIn('target machine must be available', error.exception.detail)
        with self.assertRaises(HTTPException) as error:
            ensure_product_not_assembled(self.db, self.pc.id, self.enterprise_id, self.actor)
        self.assertIn('active assembly', error.exception.detail)

    def test_draft_leaves_stock_and_snapshots_codes(self):
        row = detail(self.draft(), self.db, self.actor)
        self.assertEqual(row['snapshot']['components'][0]['code'], 'RAM001')
        self.assertEqual(self.component.statut, 'disponible')
        self.assertEqual(self.ram.quantite, 1)

    def test_validate_cancel_and_retries(self):
        aid = self.draft()
        validate(aid, self.db, self.actor)
        validate(aid, self.db, self.actor)
        self.assertEqual(self.component.statut, 'integre')
        self.assertEqual(self.ram.quantite, 0)
        self.assertEqual(self.pc.quantite, 1)
        self.assertEqual(sellable_product_quantity(self.db, self.ram, self.enterprise_id), 0)
        self.assertEqual(sellable_product_quantity(self.db, self.pc, self.enterprise_id), 1)
        cancel(aid, self.db, self.actor)
        cancel(aid, self.db, self.actor)
        self.assertEqual(self.component.statut, 'disponible')
        self.assertEqual(self.ram.quantite, 1)
        with self.assertRaises(HTTPException):
            validate(aid, self.db, self.actor)

    def test_competing_draft_rejected(self):
        first, second = self.draft(), self.draft()
        validate(first, self.db, self.actor)
        with self.assertRaises(HTTPException):
            validate(second, self.db, self.actor)
        self.assertEqual(self.db.get(Assembly, second).status, 'draft')

    def test_sold_component_rejected_at_validation(self):
        aid = self.draft()
        self.component.statut = 'vendu'
        self.db.commit()
        with self.assertRaises(HTTPException):
            validate(aid, self.db, self.actor)

    def test_sold_target_cannot_be_disassembled(self):
        aid = self.draft()
        validate(aid, self.db, self.actor)
        self.target.statut = 'vendu'
        self.db.commit()
        with self.assertRaises(HTTPException):
            cancel(aid, self.db, self.actor)
        self.assertEqual(self.component.statut, 'integre')

    def test_enterprise_isolation(self):
        aid = self.draft()
        other = SimpleNamespace(active_enterprise_id=self.enterprise_id + 100)
        for operation in (detail, validate, cancel):
            with self.assertRaises(HTTPException) as error:
                operation(aid, self.db, other)
            self.assertEqual(error.exception.status_code, 404)
        self.assertEqual(list_drafts(0, 30, None, self.db, other), [])

    def test_cross_enterprise_component_rejected(self):
        self.component.enterprise_id = None
        self.db.commit()
        with self.assertRaises(HTTPException):
            self.draft()

    def test_stock_cleanup_and_transfer_guards(self):
        validate(self.draft(), self.db, self.actor)
        for product in (self.pc, self.ram):
            with self.assertRaises(HTTPException):
                ensure_product_not_assembled(self.db, product.id, self.enterprise_id)
        with self.assertRaises(HTTPException):
            ensure_units_transferable(self.db, [self.target.id], self.enterprise_id)
        result = attach_reusable_unit(self.component, self.pc, enterprise_id=self.enterprise_id)
        self.assertEqual(result.action, 'conflict')

    def test_product_listing_and_unit_search(self):
        aid = self.draft()
        self.assertEqual(list_drafts(0, 30, self.ram.id, self.db, self.actor)[0]['id'], aid)
        self.assertEqual(search_units('RAM001', 0, 30, self.db, self.actor)[0]['unit_id'], self.component.id)
        validate(aid, self.db, self.actor)
        self.assertEqual(search_units('RAM001', 0, 30, self.db, self.actor), [])

    def test_unit_search_covers_beyond_first_page(self):
        units = [UniteProduit(produit_id=self.ram.id, enterprise_id=self.enterprise_id,
            code_barre=f'EXTRA-{i:03}', tracabilite=f'QR-EXTRA-{i:03}', statut='disponible') for i in range(65)]
        self.db.add_all(units)
        self.db.commit()
        found = search_units('EXTRA-064', 0, 30, self.db, self.actor)
        self.assertEqual([u['unit_id'] for u in found], [units[-1].id])
        pages = [search_units('RAM', offset, 30, self.db, self.actor) for offset in (0, 30, 60)]
        self.assertEqual(len({u['unit_id'] for page in pages for u in page}), 66)
        excluded = ','.join(str(u['unit_id']) for u in pages[0])
        self.assertEqual(len(search_units('RAM', 0, 30, self.db, self.actor, excluded)), 30)

    def test_unit_search_words_characteristics_and_spacing(self):
        self.pc.nom = 'HP OmnibookFD0125'
        self.pc.caracteristiques = 'Core    5 SSD 512 Go'
        self.db.commit()
        for search in ('fd0125', 'HP fd0125', 'core5', '512 HP', 'core    5'):
            result = search_units(search, 0, 30, self.db, self.actor)
            self.assertIn(self.target.id, [u['unit_id'] for u in result], search)

    def test_reassigned_unit_invalidates_draft(self):
        aid = self.draft()
        self.component.produit_id = self.pc.id
        self.db.commit()
        with self.assertRaises(HTTPException):
            validate(aid, self.db, self.actor)

    def test_product_delete_rejected_for_active_assembly(self):
        from app.routes.produit import delete_produit
        validate(self.draft(), self.db, self.actor)
        with self.assertRaises(HTTPException) as error:
            delete_produit(self.pc.id, self.db, self.actor)
        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNone(self.pc.date_suppression)

    def test_cleanup_cannot_remove_assembled_machine(self):
        from app.routes.unite_produit import cleanup_company_stock, STOCK_CLEANUP_CONFIRMATION
        from app.schemas.unite_produit_schema import StockCleanupRequest
        validate(self.draft(), self.db, self.actor)
        with self.assertRaises(HTTPException) as error:
            cleanup_company_stock(StockCleanupRequest(confirmation=STOCK_CLEANUP_CONFIRMATION),
                db=self.db, current_user=self.actor,
                enterprise_context=SimpleNamespace(enterprise_id=self.enterprise_id))
        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNotNone(self.db.get(UniteProduit, self.target.id))

    def test_selected_product_pdf_contains_assembly(self):
        from unittest.mock import patch
        from app.routes import produit
        validate(self.draft(), self.db, self.actor)
        original = produit.Paragraph
        seen = []
        def paragraph(text, *args, **kwargs):
            seen.append(text)
            return original(text, *args, **kwargs)
        for language, title, status in [('fr', 'Rapport personnalisé des produits', 'Validé'), ('en', 'Custom product report', 'Validated')]:
            with self.subTest(language=language):
                self.actor.interface_language = language
                seen.clear()
                with patch.object(produit, 'Paragraph', side_effect=paragraph):
                    response = produit.export_selected_products_report([self.pc.id, self.ram.id], self.db, self.actor)
                self.assertEqual(response.media_type, 'application/pdf')
                self.assertIn(title, seen)
                self.assertTrue(any('PC001' in text and 'RAM001' in text and status in text for text in seen))


if __name__ == '__main__':
    unittest.main()
