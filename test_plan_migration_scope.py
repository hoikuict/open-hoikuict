"""Legacy plan revisions must be created only in the requesting nursery."""
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from database import get_session
from plan_docs.auth_adapter import Role, StaffUser, resolve_plan_docs_staff_user
from plan_docs.db_models import PlanDocumentHeadRow, PlanDocumentRow, PlanRevisionRow
from plan_docs.routers.documents import router
from plan_docs.store import SqlModelDocumentRepository


class PlanMigrationScopeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            for identifier, nursery in ((1, "own"), (2, "other")):
                db.add(PlanDocumentRow(
                    id=identifier, document_type="daily_plan", status="approved", target_date="2026-12-01",
                    title="旧日案", classroom_ref="A", owner_name="担任", nursery_ref=nursery,
                ))
            db.commit()

        def session():
            with Session(self.engine) as db:
                yield db

        app = FastAPI()
        app.include_router(router, prefix="/plans")
        app.dependency_overrides[get_session] = session
        app.dependency_overrides[resolve_plan_docs_staff_user] = lambda: StaffUser(
            role=Role.ADMIN, actor_ref="staff:1", nursery_ref="own", classroom_refs=("A",), name="園長",
        )
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_rejected_legacy_plan_never_writes_a_head_or_revision(self):
        for path in ("/plans/api/documents/2", "/plans/documents/2/edit", "/plans/api/daily/2/execution-changes"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                with Session(self.engine) as db:
                    self.assertEqual(db.exec(select(PlanDocumentHeadRow)).all(), [])
                    self.assertEqual(db.exec(select(PlanRevisionRow)).all(), [])

    def test_first_read_in_own_nursery_migrates_an_approved_plan_once(self):
        for _ in range(2):
            self.assertEqual(self.client.get("/plans/api/documents/1").status_code, 200)
        with Session(self.engine) as db:
            head = db.exec(select(PlanDocumentHeadRow)).one()
            revision = db.exec(select(PlanRevisionRow)).one()
            self.assertEqual((head.document_id, head.nursery_ref), (1, "own"))
            self.assertEqual((revision.document_id, revision.reason, revision.created_by), (1, "migrated", "system:migration"))
            self.assertEqual(head.current_revision_id, revision.id)
            self.assertEqual(head.approved_revision_id, revision.id)
            self.assertEqual(head.review_revision_id, revision.id)

    def test_direct_session_repository_can_still_migrate_a_plan(self):
        with Session(self.engine) as db:
            repository = SqlModelDocumentRepository(db)
            self.assertEqual(repository.get(2).nursery_ref, "other")
            public_id = repository.head(2).public_id
        self.assertEqual(self.client.get(f"/plans/api/daily/{public_id}/execution-changes").status_code, 404)
        with Session(self.engine) as db:
            self.assertEqual(db.exec(select(PlanRevisionRow)).one().document_id, 2)
