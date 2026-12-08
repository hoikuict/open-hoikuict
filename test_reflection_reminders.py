"""Isolated nursery deadline, assignment, reminder and HTTP permission checks."""
from datetime import date, datetime, timezone
from unittest.mock import patch
import unittest

from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

import child_records.models  # noqa: F401 - register related SQLModel tables
from auth import Role
from csrf import CsrfTokenMiddleware, verify_csrf
from database import get_session
from models import User, Classroom, StaffClassroomAssignment as Assignment
from plan_docs.auth_adapter import DEFAULT_NURSERY_REF as NURSERY
from plan_docs.db_models import (PlanDocumentRow as Document, PlanDocumentHeadRow as Head,
    PlanReflectionDraftRow as Draft, PlanReflectionReviewRow as Review,
    PlanDailyReflectionRow as Legacy, PlanDailyReflectionDeadlineRow as Deadline)
from plan_docs.services import reflection_reminders as service
import routers.settings as settings
import routers.staff_portal as portal
from testing_helpers import authenticate_mock_staff, configure_test_environment


class ReflectionReminderTests(unittest.TestCase):
    def setUp(self):
        configure_test_environment()
        self.env = patch.dict('os.environ', {'HOIKU_NURSERY_REF': NURSERY,
            'HOIKU_DAILY_REFLECTION_REMINDER_TIME': '16:30', 'HOIKUICT_CSRF_ENFORCE': '1'})
        self.env.start(); self.addCleanup(self.env.stop)
        self.clock = patch.object(service, 'utc_now', return_value=datetime(2026,12,8,8,tzinfo=timezone.utc))
        self.clock.start(); self.addCleanup(self.clock.stop)
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread':False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine); self.addCleanup(self.engine.dispose)
        with Session(self.engine) as db:
            db.add_all([Classroom(id=1, name='見本A組'),Classroom(id=2,name='見本B組')])
            self.ids=[]
            for number,role in enumerate(['can_edit','can_edit','can_edit','admin','view_only']):
                user=User(email=f'teacher{number}@example.invalid',display_name=f'見本職員{number}',staff_role=role)
                db.add(user);db.flush();self.ids.append(user.id)
            db.add_all([Assignment(staff_user_id=self.ids[i], classroom_id=1,
                assignment_role='primary' if i<2 else 'support', starts_on=date(2026,4,1)) for i in range(3)])
            db.commit()
        self.app=FastAPI(dependencies=[Depends(verify_csrf)])
        self.app.add_middleware(CsrfTokenMiddleware)
        self.app.include_router(settings.router);self.app.include_router(portal.router)
        def session():
            with Session(self.engine) as db: yield db
        self.app.dependency_overrides[get_session]=session
        self.client=TestClient(self.app);self.addCleanup(self.client.close)
        self.login(0)

    def login(self,i):
        authenticate_mock_staff(self.client, user_id=self.ids[i], role=Role.ADMIN if i==3 else Role.CAN_EDIT)

    def doc(self,day='2026-12-08',**kwargs):
        values=dict(document_type='daily_plan',status='draft',title='見本の日案',nursery_ref=NURSERY,
            classroom_ref='見本A組',owner_name='他クラスの代筆者',actor_ref=f'staff:{self.ids[2]}',target_date=day)
        values.update(kwargs)
        with Session(self.engine) as db:
            row=Document(**values);db.add(row);db.commit();return row.id

    def items(self,i=0,now=None):
        with Session(self.engine) as db:
            return service.list_reminders(db,staff_user_id=self.ids[i],now=now)

    def state(self,doc,status,values=None,review=False):
        with Session(self.engine) as db:
            draft=db.exec(select(Draft).where(Draft.document_id==doc)).first()
            if not draft:draft=Draft(document_id=doc,period=-1,updated_by='test')
            draft.status=status;draft.values=values or [''];db.add(draft);db.flush()
            if review:db.add(Review(draft_id=draft.id,document_id=doc,nursery_ref=NURSERY,draft_version=1,
                status='returned' if status=='returned' else 'approved',requested_by='test',requested_by_name='見本',decision_comment='<b>理由</b>'))
            db.commit()

    def save(self,value='17:00',revision=0,day='2026-12-09',now=None):
        with Session(self.engine) as db:
            return service.save_deadline(db,nursery_ref=NURSERY,value=value,revision=revision,effective_date=day,actor_ref='test',now=now)

    def post(self,value='17:00',revision=0,day='2026-12-09',csrf=True):
        self.client.get('/settings/daily-reflection-deadline')
        data=dict(deadline_time=value,revision=revision,effective_date=day)
        if csrf:data['csrf_token']=self.client.cookies.get('hoikuict_csrf')
        return self.client.post('/settings/daily-reflection-deadline',data=data,follow_redirects=False)

    def test_primary_teachers_instead_of_author_and_all_admin(self):
        self.doc();self.doc(classroom_ref='見本B組')
        self.assertEqual([len(self.items(i)) for i in range(5)],[1,1,0,2,0])

    def test_assignment_on_target_date_and_inclusive_end(self):
        with Session(self.engine) as db:
            row=db.exec(select(Assignment).where(Assignment.staff_user_id==self.ids[0])).one()
            row.ends_on=date(2026,12,7);db.add(row);db.commit()
        self.doc('2026-12-07');self.doc();self.doc('2026-03-31')
        self.assertEqual([r['target_date'] for r in self.items()],['2026-12-07'])

    def test_deadline_boundary_and_next_day_persistence(self):
        self.doc()
        for when,count in [('2026-12-08T16:29:59',0),('2026-12-08T16:30:00',1),('2026-12-09T00:00:00',1),('2027-01-01T08:00:00',1)]:
            with self.subTest(when=when):self.assertEqual(len(self.items(now=datetime.fromisoformat(when))),count)

    def test_weekend_and_holiday_not_excluded(self):
        for day in ['2026-12-05','2026-12-06','2026-11-23']:self.doc(day)
        self.assertEqual(len(self.items()),3)

    def test_future_deleted_archived_other_nursery_and_type_excluded(self):
        for kwargs in [dict(day='2026-12-09'),dict(status='archived'),dict(nursery_ref='別園'),dict(document_type='weekly_plan'),dict(day='invalid')]:self.doc(**kwargs)
        doc=self.doc()
        with Session(self.engine) as db:
            db.add(Head(document_id=doc,nursery_ref=NURSERY,classroom_ref='見本A組',deleted_at=service.utc_now()));db.commit()
        self.assertEqual(self.items(3),[])

    def test_submitted_states_excluded_for_all_teachers(self):
        doc=self.doc()
        for status in ['pending','approved']:
            self.state(doc,status,['提出済'])
            self.assertEqual(self.items(),[]);self.assertEqual(self.items(1),[]);self.assertEqual(self.items(3),[])

    def test_missing_and_draft_remain_until_request(self):
        doc=self.doc();self.assertEqual(self.items()[0]['label'],'未入力')
        self.state(doc,'draft',['途中']);self.assertEqual(self.items()[0]['label'],'下書き・未提出')
        self.assertEqual(len(self.items()),1)

    def test_return_withdraw_revise_appear_before_deadline(self):
        for status in ['returned','withdrawn','draft']:
            doc=self.doc();self.state(doc,status,['再提出'],review=True)
        self.assertEqual(len(self.items(now=datetime(2026,12,8,9))),3)
        self.assertEqual(len(self.items(now=datetime(2026,12,7,9))),0)

    def test_legacy_submitted_and_draft_authoritative(self):
        doc=self.doc()
        with Session(self.engine) as db:
            db.add(Legacy(document_id=doc,status='submitted',body='旧反省',updated_by='test'));db.commit()
        self.assertEqual(self.items(),[])
        self.state(doc,'draft',['修正']);self.assertEqual(len(self.items()),1)

    def test_inactive_staff_and_invalid_ids(self):
        self.doc()
        with Session(self.engine) as db:
            user=db.get(User,self.ids[0]);user.is_active=False;db.add(user);db.commit()
            self.assertEqual(service.list_reminders(db,staff_user_id='invalid'),[])
        self.assertEqual(self.items(),[])

    def test_initial_and_read_only_get(self):
        self.login(3);r=self.client.get('/settings/daily-reflection-deadline')
        self.assertEqual(r.status_code,200);self.assertIn('16:30',r.text);self.assertIn('no-store',r.headers['cache-control'])
        with Session(self.engine) as db:self.assertEqual(db.exec(select(Deadline)).all(),[])

    def test_next_day_change_preserves_past_and_initial_fallback(self):
        self.save()
        with Session(self.engine) as db:
            self.assertEqual(service.document_deadline(db,NURSERY,'2026-12-08'),'16:30')
            self.assertEqual(service.document_deadline(db,NURSERY,'2026-12-09'),'17:00')
            with patch.dict('os.environ',{'HOIKU_DAILY_REFLECTION_REMINDER_TIME':'12:00'}):
                self.assertEqual(service.document_deadline(db,NURSERY,'2020-01-01'),'16:30')

    def test_multiple_saves_same_day_and_future_history(self):
        self.save();self.save('18:00',revision=2)
        self.save('15:00',revision=3,day='2026-12-10',now=datetime(2026,12,9,12))
        with Session(self.engine) as db:
            self.assertEqual(service.document_deadline(db,NURSERY,'2026-12-09'),'18:00')
            self.assertEqual(service.document_deadline(db,NURSERY,'2026-12-10'),'15:00')
            self.assertEqual(len(db.exec(select(Deadline)).all()),4)

    def test_concurrent_stale_revision_and_midnight_rejected(self):
        self.save()
        for revision,day in [(0,'2026-12-09'),(2,'2026-12-08')]:
            with self.assertRaises(HTTPException) as raised:self.save(revision=revision,day=day)
            self.assertEqual(raised.exception.status_code,409)

    def test_invalid_times_do_not_write(self):
        for value in ['','24:00','16:60','1:00','12:00:00','bad']:
            with self.assertRaises(ValueError):self.save(value)
        with Session(self.engine) as db:self.assertEqual(db.exec(select(Deadline)).all(),[])

    def test_only_admin_can_get_or_post_settings_and_csrf_required(self):
        for i in [0,1,2,4]:
            self.login(i);self.assertEqual(self.client.get('/settings/daily-reflection-deadline').status_code,403)
            self.assertEqual(self.post().status_code,403)
        self.login(3);self.assertEqual(self.post(csrf=False).status_code,403)
        self.assertEqual(self.post().status_code,303)

    def test_stale_admin_cookie_does_not_authorize(self):
        self.login(3)
        with Session(self.engine) as db:
            user=db.get(User,self.ids[3]);user.staff_role='can_edit';db.add(user);db.commit()
        self.assertEqual(self.post().status_code,403)

    def test_http_conflict_preserves_input_and_current_setting(self):
        self.login(3);self.assertEqual(self.post().status_code,303)
        response=self.post('18:00')
        self.assertEqual(response.status_code,409);self.assertIn('value="18:00"',response.text);self.assertIn('17:00',response.text)

    def test_commit_failure_preserves_input_and_rolls_back(self):
        self.login(3)
        with patch.object(Session,'commit',side_effect=RuntimeError('test save failure')):
            with self.assertLogs('routers.settings',level='ERROR'):response=self.post('18:30')
        self.assertEqual(response.status_code,503);self.assertIn('value="18:30"',response.text)
        with Session(self.engine) as db:self.assertEqual(db.exec(select(Deadline)).all(),[])

    def test_partial_and_home_placement_all_items_and_escape(self):
        for _ in range(5):self.doc()
        first=self.items()[0]['document_id'];self.state(first,'returned',review=True)
        response=self.client.get('/staff/reflection-reminders')
        self.assertEqual(response.status_code,200);self.assertIn('5件',response.text);self.assertIn('<details',response.text)
        self.assertEqual(response.text.count('反省を入力する'),5);self.assertIn('&lt;b&gt;理由&lt;/b&gt;',response.text)
        home=self.client.get('/');self.assertEqual(home.status_code,200)
        self.assertLess(home.text.index('id="reflection-reminder-region"'),home.text.index('<section id="attendance"'))
        self.assertIn('no-store',response.headers['cache-control'])

    def test_partial_requires_live_staff(self):
        self.client.cookies.clear();self.assertEqual(self.client.get('/staff/reflection-reminders').status_code,401)
        self.login(0)
        with Session(self.engine) as db:
            user=db.get(User,self.ids[0]);user.is_active=False;db.add(user);db.commit()
        self.assertEqual(self.client.get('/staff/reflection-reminders').status_code,401)

    def test_load_error_is_not_zero_count(self):
        with patch.object(service,'list_reminders',side_effect=RuntimeError('test unavailable')):
            with self.assertLogs(service.logger,level='ERROR'):response=self.client.get('/staff/reflection-reminders')
        self.assertEqual(response.status_code,200);self.assertIn('取得できません',response.text);self.assertNotIn('0件',response.text)

    def test_jst_deadline_from_utc(self):
        self.doc()
        self.assertEqual(len(self.items(now=datetime(2026,12,8,7,29,tzinfo=timezone.utc))),0)
        self.assertEqual(len(self.items(now=datetime(2026,12,8,7,30,tzinfo=timezone.utc))),1)

    def test_reminder_uses_historical_deadline(self):
        self.save('18:00');self.doc();self.doc('2026-12-09')
        self.assertEqual([r['target_date'] for r in self.items(now=datetime(2026,12,9,17))],['2026-12-08'])
        self.assertEqual(len(self.items(now=datetime(2026,12,9,18))),2)


if __name__=='__main__':unittest.main()
