"""Real diary routes and adapters, isolated SQLite; no production data/network."""
import itertools
import os
from pathlib import Path
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

import auth
from csrf import CsrfTokenMiddleware, generate_csrf_token
from garden_diary_models import GardenDiary, GardenDiaryApproval, GardenDiaryAudit, GardenDiarySettings
from garden_diary_service import Body
from garden_diary_sources import calendar_sources, verdict
import garden_diary_weather as weather
from models import (User, Classroom, Child, ChildStatus, ChildProfileHistory, AttendanceRecord,
    AttendanceVerification, AttendanceVerificationStatus as AV, DailyContactEntry, ParentContactType,
    AttendanceContactConfirmation, Calendar, CalendarType, CalendarMember, CalendarMemberRole, CalendarUserPreference,
    Event, EventVisibility, EventKind, EventOverride, RecurrenceRule, RecurrenceFrequency, Message)
from routers import garden_diary as routes
from testing_helpers import authenticate_mock_staff
from time_utils import local_today, utc_now


class GardenDiaryTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{'HOIKUICT_ENV':'development','HOIKUICT_ENABLE_MOCK_AUTH':'1',
            'HOIKUICT_STAFF_AUTH_MODE':'mock','HOIKUICT_CSRF_ENFORCE':'1','HOIKUICT_COOKIE_SECURE':'0'})
        self.env.start();auth.reset_auth_backends()
        self.engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.day=local_today();self.start=datetime.combine(self.day,datetime.min.time(),tzinfo=timezone.utc)
        with Session(self.engine) as s:
            self.editor=User(email='writer@example.test',display_name='見本 記録者',staff_role='can_edit')
            self.other=User(email='other@example.test',display_name='見本 別職員',staff_role='can_edit')
            self.admin=User(email='admin@example.test',display_name='見本 園長',staff_role='admin')
            self.viewer=User(email='reader@example.test',display_name='見本 閲覧者',staff_role='view_only')
            s.add_all([self.editor,self.other,self.admin,self.viewer]);s.commit()
            for user in (self.editor,self.other,self.admin,self.viewer):s.refresh(user);s.expunge(user)
            s.add_all([Classroom(id=1,name='きいちご',display_order=1),Classroom(id=2,name='どんぐり',display_order=2)])
            s.add(Child(id=1,last_name='見本',first_name='園児',last_name_kana='ミホン',first_name_kana='エンジ',
                birth_date=self.day-timedelta(days=400),enrollment_date=self.day-timedelta(days=365),classroom_id=1))
            s.add(AttendanceVerification(child_id=1,target_date=self.day,status=AV.present,updated_by_name=self.editor.display_name))
            s.add(GardenDiarySettings(facility_name='確認用保育園',latitude=35.0,longitude=139.0))
            s.commit()
        self.app=FastAPI();self.app.add_middleware(CsrfTokenMiddleware);self.app.include_router(routes.router)
        def session_override():
            with Session(self.engine) as session:yield session
        self.app.dependency_overrides[routes.get_session]=session_override
        self.client=TestClient(self.app);self.login(self.editor)

    def tearDown(self):
        self.client.close();self.engine.dispose();self.env.stop();auth.reset_auth_backends()

    def login(self,user):
        self.client.cookies.clear()
        authenticate_mock_staff(self.client,role=auth.Role(user.staff_role),user_id=user.id,name=user.display_name)
        self.token=generate_csrf_token();self.client.cookies.set('hoikuict_csrf',self.token)

    def url(self,day=None):return '/garden-diary/api/'+(day or self.day).isoformat()
    def get(self,day=None):return self.client.get(self.url(day)).json()
    def source(self,kind,day=None):
        r=self.client.get(self.url(day)+'/sources/'+kind);self.assertEqual(r.status_code,200,r.text);return r.json()
    def body(self,day=None):
        d=self.get(day);return {k:d[k] for k in Body.model_fields}
    def ready(self,day=None):
        body=self.body(day);snapshot=self.source('attendance',day)
        body.update(attendanceSource=snapshot,attendance=snapshot['rows'],attendanceAt=snapshot['at'],
                    plansChecked=True,messagesChecked=True)
        body['sick']=[{'id':r['id'],'className':r['className'],'name':r['name'],'diagnosis':r['diagnosis']} for r in snapshot['rows'] if verdict(r)=='sick']
        for f in body['staff']:f['none']=True
        return body
    def write(self,action='save',body=None,reason='',version=None,day=None):
        payload={'action':action,'reason':reason,'version':self.get(day)['version'] if version is None else version}
        if body is not None:payload['body']=body
        return self.client.post(self.url(day),json=payload,headers={'X-CSRF-Token':self.token})
    def ok(self,response):self.assertEqual(response.status_code,200,response.text);return response.json()
    @staticmethod
    def entry(source):return {'id':source['id'],'source':source,'excluded':False,'values':{k:source.get(k,'') for k in ('title','time','location','body')}}
    def calendar(self,all_staff=True,personal=False):
        with Session(self.engine) as s:
            c=Calendar(owner_user_id=self.editor.id,name='施設共用（見本）',calendar_type=CalendarType.staff_personal if personal else CalendarType.facility_shared)
            s.add(c);s.commit();s.refresh(c)
            for u in ([self.editor,self.other,self.admin,self.viewer] if all_staff else [self.editor]):
                s.add(CalendarMember(calendar_id=c.id,user_id=u.id,role=CalendarMemberRole.owner if u==self.editor else CalendarMemberRole.viewer))
            s.commit();s.refresh(c);s.expunge(c);return c
    def event(self,calendar,**kw):
        with Session(self.engine) as s:
            e=Event(calendar_id=calendar.id,created_by_user_id=self.editor.id,title='行事（見本）',start_at=self.start,end_at=self.start+timedelta(hours=1),**kw)
            s.add(e);s.commit();s.refresh(e);s.expunge(e);return e
    def message(self,body='伝達事項（見本）',**kw):
        with Session(self.engine) as s:
            m=Message(room_id=1,author_name=self.editor.display_name,body=body,created_at=kw.pop('created_at',self.start),**kw)
            s.add(m);s.commit();s.refresh(m);s.expunge(m);return m

    def test_read_does_not_create_and_templates_render(self):
        for path in ['/garden-diary/','/garden-diary/?date='+str(self.day),self.url()]:
            r=self.client.get(path);self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.headers['cache-control'],'no-store')
        with Session(self.engine) as s:self.assertEqual(s.exec(select(GardenDiary)).all(),[])
        self.assertEqual(self.get()['writer'],self.editor.display_name)
        self.assertEqual(self.source('attendance')['classes'],['きいちご','どんぐり'])
        self.assertEqual(self.client.get('/garden-diary/?month=bad').status_code,422)

    def test_attendance_priority_matrix(self):
        for staff,punch,contact in itertools.product(['unknown','present','private','sick'],[True,False],['none','private','sick']):
            expected=staff if staff!='unknown' else 'present' if punch else contact if contact!='none' else 'unknown'
            self.assertEqual(verdict(dict(staff=staff,punch=punch,contact=contact)),expected)

    def test_actual_attendance_sources_cancel_and_illness(self):
        with Session(self.engine) as s:
            check=s.exec(select(AttendanceVerification)).one();check.status=AV.sick_absent;s.add(check)
            s.add(AttendanceRecord(child_id=1,attendance_date=self.day,check_in_at=self.start))
            s.add(DailyContactEntry(child_id=1,parent_account_id=1,target_date=self.day,contact_type=ParentContactType.absent_sick,
                absence_diagnosis='診断名（見本）',absence_symptoms='咳',updated_at=self.start));s.commit()
        row=self.source('attendance')['rows'][0];self.assertEqual(verdict(row),'sick');self.assertEqual(row['diagnosis'],'診断名（見本）')
        with Session(self.engine) as s:
            check=s.exec(select(AttendanceVerification)).one();check.status=AV.unknown;s.add(check);s.commit()
        self.assertEqual(verdict(self.source('attendance')['rows'][0]),'present')
        with Session(self.engine) as s:
            rec=s.exec(select(AttendanceRecord)).one();rec.check_in_at=None;s.add(rec);s.commit()
        self.assertEqual(verdict(self.source('attendance')['rows'][0]),'sick')
        with Session(self.engine) as s:
            entry=s.exec(select(DailyContactEntry)).one();entry.contact_type=ParentContactType.present;s.add(entry);s.commit()
        row=self.source('attendance')['rows'][0];self.assertEqual(verdict(row),'unknown');self.assertEqual(row['diagnosis'],'')

    def test_oral_contact_withdrawal_and_new_app_contact(self):
        with Session(self.engine) as s:
            check=s.exec(select(AttendanceVerification)).one();check.status=AV.unknown;s.add(check)
            s.add(AttendanceContactConfirmation(child_id=1,target_date=self.day,status=AV.sick_absent,method='電話',note='咳',recorded_by_name='職員',created_at=self.start));s.commit()
        row=self.source('attendance')['rows'][0];self.assertEqual(verdict(row),'sick');self.assertEqual(row['diagnosis'],'')
        with Session(self.engine) as s:
            s.add(AttendanceContactConfirmation(child_id=1,target_date=self.day,action='withdrawn',status=AV.sick_absent,method='電話',note='',recorded_by_name='職員'));s.commit()
        self.assertEqual(verdict(self.source('attendance')['rows'][0]),'unknown')

    def test_historical_roster_and_withdrawal_boundary(self):
        yesterday=self.day-timedelta(days=1)
        with Session(self.engine) as s:
            c=s.get(Child,1);c.status=ChildStatus.withdrawn;c.withdrawal_date=yesterday;s.add(c)
            s.add(ChildProfileHistory(child_id=1,recorded_at=datetime.combine(yesterday,datetime.min.time()),snapshot={'classroom':'旧クラス','last_name':'旧姓','first_name':'園児','status':'在園'}));s.commit()
        row=self.source('attendance',yesterday)['rows'][0];self.assertEqual(row['className'],'旧クラス');self.assertEqual(row['name'],'旧姓 園児')
        self.assertEqual(self.source('attendance')['rows'],[])

    def test_save_reload_optimistic_lock_and_sanitized_content(self):
        body=self.ready();body['weather']='晴れのち雨';body['writer']='担当する職員';body['staff'][0]['text']='該当なしなら削除'
        saved=self.ok(self.write(body=body,version=0));self.assertEqual(saved['version'],1);self.assertEqual(saved['staff'][0]['text'],'')
        self.assertEqual(self.get()['weather'],'晴れのち雨');self.assertEqual(self.write(body=body,version=0).status_code,409)
        with Session(self.engine) as s:
            audit=s.exec(select(GardenDiaryAudit)).one();self.assertEqual(audit.actor_id,str(self.editor.id));self.assertEqual(audit.snapshot['writer'],'担当する職員')

    def test_reject_tampered_sources_and_state_injection(self):
        b=self.ready();b['attendance'][0]['staff']='sick'
        self.assertEqual(self.write(body=b).status_code,422)
        b=self.ready();b['attendanceSource']['rows'][0]['staff']='sick';b['attendance']=deepcopy(b['attendanceSource']['rows'])
        self.assertEqual(self.write(body=b).status_code,422)
        b=self.ready();b['status']='approved';self.assertEqual(self.write(body=b).status_code,422)
        b=self.ready();b['sick']=[{'id':'99','className':'偽','name':'偽'}];self.assertEqual(self.write(body=b).status_code,422)
        b=self.ready();self.assertEqual(self.write(body=b,day=self.day-timedelta(days=1)).status_code,422)

    def test_lifecycle_immutable_approvals_and_reasons(self):
        self.ok(self.write('submit',self.ready()))
        self.assertEqual(self.write('approve').status_code,403)
        self.login(self.other);self.assertEqual(self.write('withdraw').status_code,403)
        self.login(self.admin);self.assertEqual(self.write('return').status_code,422)
        self.ok(self.write('return',reason='記載を確認してください'))
        self.login(self.editor);self.ok(self.write('submit',self.ready()))
        self.login(self.admin);first=self.ok(self.write('approve'));self.assertEqual(first['status'],'approved')
        self.assertEqual(self.write(body=self.body()).status_code,409)
        self.login(self.editor);self.assertEqual(self.write('revise').status_code,422)
        revised=self.ok(self.write('revise',reason='天候訂正'));self.assertEqual(revised['revision'],2)
        b=self.body();b['weather']='雨';self.ok(self.write(body=b))
        restored=self.ok(self.write('cancel-revision'));self.assertEqual(restored['weather'],first['weather']);self.assertEqual(restored['revision'],1)
        self.ok(self.write('revise',reason='天候訂正'));b=self.ready();b['weather']='雨';self.ok(self.write('submit',b))
        self.login(self.admin);second=self.ok(self.write('approve'));self.assertEqual(second['previousVersions'][0]['weather'],first['weather'])
        self.assertEqual(second['weather'],'雨');self.ok(self.write('cancel',reason='対象日の誤り'))
        recreated=self.ok(self.write('recreate',reason='再作成'));self.assertEqual(recreated['revision'],3);self.assertEqual(len(recreated['previousVersions']),2)
        with Session(self.engine) as s:self.assertEqual(len(s.exec(select(GardenDiaryApproval)).all()),2)

    def test_withdraw_and_changed_source_requires_refresh(self):
        self.ok(self.write('submit',self.ready()));self.assertEqual(self.ok(self.write('withdraw'))['status'],'draft')
        body=self.ready()
        with Session(self.engine) as s:
            r=s.exec(select(AttendanceVerification)).one();r.status=AV.unknown;s.add(r);s.commit()
        self.assertEqual(self.write('submit',body).status_code,409)
        pending=self.ok(self.write('submit',self.ready()))
        self.assertEqual(pending['status'],'pending')
        self.assertEqual(verdict(pending['attendance'][0]),'unknown')
        self.login(self.admin)
        approved=self.ok(self.write('approve'))
        self.assertEqual(approved['status'],'approved')
        self.assertEqual(verdict(approved['attendance'][0]),'unknown')

    def test_missing_attendance_still_requires_retrieval(self):
        body=self.ready();body.update(attendance=None,attendanceSource=None,attendanceAt=None,sick=[])
        self.assertEqual(self.write('submit',body).status_code,422)

    def test_future_and_closed_day(self):
        future=self.day+timedelta(days=1);self.ok(self.write(body=self.ready(future),day=future))
        self.assertEqual(self.write('submit',self.ready(future),day=future).status_code,422)
        b=self.ready();b.update(open=False,closedReason='休園');self.assertEqual(self.write('submit',b).status_code,422)
        b=self.body();b.update(open=False,closedReason='休園',plansChecked=True,messagesChecked=True)
        for f in b['staff']:f['none']=True
        self.assertEqual(self.write('submit',b).status_code,422)
        with Session(self.engine) as s:
            check=s.exec(select(AttendanceVerification)).one();check.status=AV.unknown;s.add(check);s.commit()
        self.ok(self.write('submit',b))

    def test_calendar_scope_and_snapshot_edits_do_not_write_source(self):
        shared=self.calendar();e=self.event(shared,description='長文の内容')
        self.event(shared,visibility=EventVisibility.private)
        self.event(self.calendar(all_staff=False,personal=True));self.event(self.calendar(personal=True))
        sources=self.source('plans');self.assertEqual(len(sources),1);self.assertTrue(sources[0]['url'].startswith('/events/'))
        self.assertEqual(sources[0]['fetchedById'],str(self.editor.id));self.assertIn('JST',sources[0]['fetchedAt'])
        b=self.ready();entry=self.entry(sources[0]);entry['values']['title']='日誌で修正';b['plans']=[entry];self.ok(self.write(body=b))
        with Session(self.engine) as s:self.assertEqual(s.get(Event,e.id).title,'行事（見本）')
        b=self.body();b['plans']=[];saved=self.ok(self.write(body=b));self.assertTrue(saved['plans'][0]['excluded'])
        self.assertEqual(saved['plans'][0]['values']['title'],'日誌で修正')

    def test_shared_calendar_import_does_not_depend_on_lazy_memberships(self):
        shared=self.calendar(all_staff=False);event=self.event(shared)
        self.event(shared,visibility=EventVisibility.private)
        with Session(self.engine) as s:
            s.add(CalendarUserPreference(calendar_id=shared.id,user_id=self.editor.id,is_visible=False))
            late=User(email='new-staff@example.test',display_name='見本 新任者',staff_role='can_edit')
            s.add(late);s.commit();s.refresh(late);s.expunge(late)
            before_members=[deepcopy(m.model_dump()) for m in s.exec(select(CalendarMember)).all()]
            before_prefs=[deepcopy(p.model_dump()) for p in s.exec(select(CalendarUserPreference)).all()]
            conn=s.connection();conn.exec_driver_sql('PRAGMA query_only=ON')
            try:
                for user in (self.editor,self.other,self.admin,self.viewer,late):
                    sources=calendar_sources(s,user,self.day)
                    self.assertEqual([r['eventId'] for r in sources],[str(event.id)])
            finally:conn.exec_driver_sql('PRAGMA query_only=OFF')
        # New staff can import and save without first opening the calendar.
        self.login(late);sources=self.source('plans');body=self.ready()
        body['plans']=[self.entry(sources[0])];self.ok(self.write(body=body))
        self.assertEqual(self.body()['plans'][0]['source']['eventId'],str(event.id))
        with Session(self.engine) as s:
            self.assertEqual([m.model_dump() for m in s.exec(select(CalendarMember)).all()],before_members)
            self.assertEqual([p.model_dump() for p in s.exec(select(CalendarUserPreference)).all()],before_prefs)

    def test_shared_calendar_archive_or_type_change_before_save_is_rejected(self):
        shared=self.calendar(all_staff=False);self.event(shared)
        sources=self.source('plans');self.assertEqual(len(sources),1)
        body=self.ready();body['plans']=[self.entry(sources[0])]
        with Session(self.engine) as s:
            calendar=s.get(Calendar,shared.id);calendar.is_archived=True;s.add(calendar);s.commit()
        self.assertEqual(self.source('plans'),[])
        self.assertEqual(self.write(body=body).status_code,409)
        with Session(self.engine) as s:
            calendar=s.get(Calendar,shared.id);calendar.is_archived=False
            calendar.calendar_type=CalendarType.staff_personal;s.add(calendar);s.commit()
        self.assertEqual(self.source('plans'),[])
        self.assertEqual(self.write(body=body).status_code,409)

    def test_calendar_moved_occurrence_and_cancelled_override(self):
        c=self.calendar()
        with Session(self.engine) as s:
            r=RecurrenceRule(freq=RecurrenceFrequency.daily,count=2);s.add(r);s.commit();s.refresh(r)
            e=Event(calendar_id=c.id,created_by_user_id=self.editor.id,title='繰返し',kind=EventKind.series_master,recurrence_rule_id=r.id,
                start_at=self.start-timedelta(days=10),end_at=self.start-timedelta(days=10)+timedelta(hours=1));s.add(e);s.commit();s.refresh(e)
            ov=EventOverride(series_event_id=e.id,original_start_at=self.start-timedelta(days=10),start_at=self.start,end_at=self.start+timedelta(hours=2),created_by_user_id=self.editor.id)
            s.add(ov);s.commit();s.refresh(ov);oid=ov.id
        self.assertEqual(len(self.source('plans')),1)
        with Session(self.engine) as s:
            ov=s.get(EventOverride,oid);ov.is_cancelled=True;s.add(ov);s.commit()
        self.assertEqual(self.source('plans'),[])

    def test_calendar_jst_all_day_spanning_and_cancelled_series(self):
        from models import EventLifecycleStatus
        c=self.calendar()
        with Session(self.engine) as s:
            boundary=self.start-timedelta(hours=9)
            for title,start,end,all_day,status in [
                ('終日',boundary,boundary+timedelta(days=1),True,EventLifecycleStatus.confirmed),
                ('複数日',boundary-timedelta(days=1),boundary+timedelta(days=2),False,EventLifecycleStatus.confirmed),
                ('前日まで',boundary-timedelta(hours=1),boundary,False,EventLifecycleStatus.confirmed),
                ('明日から',boundary+timedelta(days=1),boundary+timedelta(days=2),True,EventLifecycleStatus.confirmed),
                ('中止予定',self.start,self.start+timedelta(hours=1),False,EventLifecycleStatus.cancelled)]:
                s.add(Event(calendar_id=c.id,created_by_user_id=self.editor.id,title=title,start_at=start,end_at=end,is_all_day=all_day,status=status))
            s.commit()
        sources=self.source('plans');self.assertEqual({v['title'] for v in sources},{'終日','複数日','中止予定'})
        self.assertEqual(next(v for v in sources if v['title']=='終日')['time'],'終日')
        self.assertEqual(next(v for v in sources if v['title']=='中止予定')['at'],'中止')
        self.assertIn('〜',next(v for v in sources if v['title']=='複数日')['time'])

    def test_backup_preserves_all_diary_tables(self):
        from scripts.backup_runtime import _copy_sqlite_database
        self.ok(self.write('submit',self.ready()));self.login(self.admin);self.ok(self.write('approve'))
        models=[GardenDiary,GardenDiaryApproval,GardenDiaryAudit,GardenDiarySettings]
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'source.sqlite';destination=Path(directory)/'copy.sqlite'
            disk=create_engine('sqlite:///'+source.as_posix())
            SQLModel.metadata.create_all(disk,tables=[m.__table__ for m in models])
            with Session(self.engine) as original,Session(disk) as copy:
                for model in models:
                    for row in original.exec(select(model)).all():copy.add(model(**row.model_dump()))
                copy.commit()
            disk.dispose();_copy_sqlite_database(source,destination)
            restored=create_engine('sqlite:///'+destination.as_posix())
            with Session(restored) as s:
                self.assertEqual(s.get(GardenDiary,self.day).status,'approved')
                self.assertEqual(s.exec(select(GardenDiaryApproval)).one().snapshot['writer'],self.editor.display_name)
                self.assertEqual(len(s.exec(select(GardenDiaryAudit)).all()),2)
                self.assertEqual(s.get(GardenDiarySettings,1).latitude,35)
            restored.dispose()

    def test_source_permission_change_between_import_and_save(self):
        c=self.calendar();e=self.event(c);b=self.ready();b['plans']=[self.entry(self.source('plans')[0])]
        with Session(self.engine) as s:
            event=s.get(Event,e.id);event.visibility=EventVisibility.private;s.add(event);s.commit()
        self.assertEqual(self.write(body=b).status_code,409)

    def test_timeline_full_day_replies_and_deleted_parent(self):
        parent=self.message('古い親投稿',created_at=self.start-timedelta(days=5))
        for i in range(8):self.message('全件 '+str(i))
        reply=self.message('返信内容'*500,parent_message_id=parent.id)
        self.message('削除本文',deleted_at=utc_now())
        sources=self.source('messages');self.assertEqual(len(sources),9)
        r=next(x for x in sources if x['id']==f'message:{reply.id}');self.assertIn('古い親投稿',r['parent']);self.assertEqual(len(r['body']),2000)
        self.assertEqual(r['url'],f'/staff-rooms/threads/{parent.id}')
        b=self.ready();b['messages']=[self.entry(r)];self.ok(self.write(body=b))
        with Session(self.engine) as s:
            m=s.get(Message,parent.id);m.deleted_at=utc_now();s.add(m);s.commit()
        new=next(x for x in self.source('messages') if x['id']==r['id']);self.assertEqual(new['parent'],'元の投稿は削除されています。')
        self.ok(self.write(body=self.body()))  # Saved document remains a dated snapshot.

    def test_roles_csrf_invalid_and_large_payload(self):
        b=self.ready();self.assertEqual(self.client.post(self.url(),json={'action':'save','version':0,'body':b}).status_code,403)
        self.assertEqual(self.client.post(self.url(),content='x'*(4*1024*1024+1),headers={'X-CSRF-Token':self.token}).status_code,413)
        self.login(self.viewer);self.assertEqual(self.client.get(self.url()).status_code,200)
        self.assertEqual(self.write(body=b).status_code,403);self.assertEqual(self.client.get(self.url()+'/sources/plans').status_code,403)
        self.assertEqual(self.client.get('/garden-diary/settings').status_code,403)
        self.client.cookies.clear();self.assertIn(self.client.get(self.url()).status_code,(401,403))
        self.login(self.editor)
        with Session(self.engine) as s:
            u=s.get(User,self.editor.id);u.is_active=False;s.add(u);s.commit()
        self.assertIn(self.client.get(self.url()).status_code,(401,403))

    def test_settings_validation_version_and_weather_roundtrip(self):
        self.login(self.admin);r=self.client.get('/garden-diary/settings');self.assertEqual(r.status_code,200,r.text)
        data={'csrf_token':self.token,'version':1,'facility_name':'確認用保育園','latitude':'nan','longitude':'139','weather_hour':9}
        self.assertEqual(self.client.post('/garden-diary/settings',data=data).status_code,422)
        data['latitude']='35';r=self.client.post('/garden-diary/settings',data=data,follow_redirects=False);self.assertEqual(r.status_code,303,r.text)
        self.assertEqual(self.client.post('/garden-diary/settings',data=data).status_code,409)
        value={'provider':'Open-Meteo','label':'晴れ','targetAt':str(self.day)+' 09:00 JST','fetchedAt':'確認用','latitude':35.0,'longitude':139.0}
        with patch.object(routes,'get_weather',return_value=value):
            source=self.client.get(self.url()+'/weather').json()
        source.update(latitude=35,longitude=139)  # Same numeric values after browser JSON.stringify.
        b=self.ready();b.update(weatherSource=source,weather='雨',weatherManual=True);self.ok(self.write(body=b))
        self.assertEqual(self.get()['weatherSource']['label'],'晴れ');self.assertTrue(self.get()['weatherManual'])
        b=self.body();b['weather']='';self.ok(self.write(body=b));self.assertEqual(self.get()['weather'],'')
        with patch.object(routes,'get_weather',side_effect=weather.WeatherUnavailable('取得失敗')):
            self.assertEqual(self.client.get(self.url()+'/weather').status_code,503)
        self.assertEqual(self.get()['weatherSource'],source)


class GardenWeatherTests(unittest.TestCase):
    def setUp(self):weather._cache.clear();self.day=local_today()
    def call(self,reply,day=None):
        requests=[]
        def handler(request):
            requests.append(request)
            if isinstance(reply,Exception):raise reply
            return httpx.Response(200,json=reply)
        original=httpx.Client
        def client(**kw):return original(transport=httpx.MockTransport(handler),**kw)
        with patch.object(weather.httpx,'Client',side_effect=client):
            result=weather.get_weather(day or self.day,35,139,9)
        return result,requests
    def response(self,code=0,day=None):return {'utc_offset_seconds':32400,'hourly':{'time':[str(day or self.day)+'T09:00'],'weather_code':[code]}}
    def test_code_time_parameters_cache_and_archive(self):
        result,requests=self.call(self.response());self.assertEqual(result['label'],'晴れ');self.assertEqual(len(requests),1)
        self.assertEqual(requests[0].url.params['timezone'],'Asia/Tokyo');self.assertEqual(requests[0].url.params['hourly'],'weather_code')
        result['label']='書換';cached,requests=self.call(None);self.assertEqual(cached['label'],'晴れ');self.assertEqual(requests,[])
        old=self.day-timedelta(days=10);result,requests=self.call(self.response(63,old),old)
        self.assertEqual(requests[0].url.host,'archive-api.open-meteo.com');self.assertEqual(requests[0].url.params['models'],'era5');self.assertEqual(result['label'],'雨')
    def test_invalid_or_missing_weather_safe_failure(self):
        cases=[self.response(None),self.response(True),self.response(100),{},[],{'utc_offset_seconds':0},self.response()|{'hourly':{'time':[],'weather_code':[]}},httpx.ConnectError('unavailable')]
        for reply in cases:
            with self.subTest(reply=reply),self.assertRaises(weather.WeatherUnavailable):self.call(reply)
    def test_missing_settings_range_and_future(self):
        for lat,lon,hour,day in [(None,None,9,self.day),(float('nan'),139,9,self.day),(91,139,9,self.day),(35,139,24,self.day),(35,139,9,self.day+timedelta(days=16))]:
            with self.assertRaises(weather.WeatherUnavailable):weather.get_weather(day,lat,lon,hour)


if __name__=='__main__':unittest.main()
