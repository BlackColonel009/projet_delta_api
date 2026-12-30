from unittest import TestCase
from types import SimpleNamespace
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.main
from app.database import Base, get_db
from app.models.model_user import User, SubUser
from app.routes.auth import router
from app.utils.security import create_access_token, get_active_user
from app.utils.permissions import check_role
from app.utils.enterprise_context import get_active_enterprise_context
from app.utils.subscription_guard import require_active_subscription


class PageAccessTests(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        db = Session(engine)
        self.addCleanup(db.close)
        for i in [1, 2]:
            db.add(User(id=i, email=f"owner{i}@example.org", password_hash="test",
                        is_main_user=True, societe_ou_entreprise="Test"))
            db.add(SubUser(id=i, parent_user_id=i, role="Technicien(ne)",
                           username="member", password_hash="test"))
        db.commit()
        api = FastAPI()
        api.include_router(router, prefix="/auth")
        api.dependency_overrides[get_db] = lambda: db
        api.dependency_overrides[require_active_subscription] = lambda: True

        def context(actor=Depends(get_active_user)):
            return SimpleNamespace(actor=actor, enterprise_id=1, group_id=1,
                enterprise=SimpleNamespace(is_primary=True, business_type="commerce"))

        api.dependency_overrides[get_active_enterprise_context] = context

        @api.get("/dashboard/caisse")
        @api.get("/dashboard/overview")
        @api.post("/depenses/")
        @api.get("/depenses/")
        def read(actor=Depends(check_role(["admin"]))):
            return actor.id

        @api.get("/enterprises/group-dashboard")
        def direct(actor=Depends(get_active_user)):
            return actor.id

        self.client = TestClient(api)
        self.addCleanup(self.client.close)
        self.db = db
        self.member = self.headers("owner1@example.org:member")
        self.owner = self.headers("owner1@example.org")

    def headers(self, subject):
        return {"Authorization": "Bearer " + create_access_token({"sub": subject})}

    def save(self, access, uid=1):
        return self.client.put(f"/auth/subuser/{uid}/access", json=access, headers=self.owner)

    def test_cash_and_finance_independent_with_same_token(self):
        for cash in (True, False):
            self.assertEqual(self.save({"cash":cash,"finance":not cash}).status_code, 200)
            for path, allowed in (("caisse",cash),("overview",not cash)):
                response = self.client.get("/dashboard/"+path, headers=self.member)
                self.assertEqual(response.status_code, 200 if allowed else 403)
        self.assertEqual(self.save({}).status_code, 200)
        self.assertEqual(self.client.get("/dashboard/overview",headers=self.member).status_code,403)

    def test_permissions_are_scoped_and_strict(self):
        self.assertEqual(self.save({"cash":True},2).status_code,404)
        self.assertEqual(self.save({"purchases":True}).status_code,422)
        self.assertEqual(self.save({"cash":"false"}).status_code,422)
        result = self.client.put("/auth/subuser/1/access",json={"cash":True},headers=self.member)
        self.assertIn(result.status_code, (401,403))
        self.assertIsNone(self.db.get(SubUser,2).page_access)

    def test_no_write_grant_and_director_revocation(self):
        self.assertEqual(self.save({"expenses":True}).status_code,200)
        self.assertEqual(self.client.get("/depenses/",headers=self.member).status_code,200)
        self.assertEqual(self.client.post("/depenses/",headers=self.member).status_code,403)
        self.db.get(SubUser,1).role = "Directeur"
        self.db.commit()
        self.assertEqual(self.save({"finance":False}).status_code,200)
        self.assertEqual(self.client.get("/enterprises/group-dashboard",headers=self.member).status_code,403)
        self.assertEqual(self.client.get("/dashboard/overview",headers=self.member).status_code,403)
        self.assertEqual(self.client.get("/dashboard/caisse",headers=self.member).status_code,200)
