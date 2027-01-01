import re
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from sqlmodel import Session, select
from auth import Role, StaffUser
from models import Message
from message_timeline import timeline_batch, timeline_page, timeline_revision
import test_message_timeline as timeline_tests
import test_staff_rooms as staff_tests
import routers.staff_rooms as staff_rooms
import test_class_kiosk as kiosk_tests


class TimelinePeriodTests(unittest.TestCase):
    setUp = timeline_tests.MessageTimelineTests.setUp
    tearDown = timeline_tests.MessageTimelineTests.tearDown
    add = timeline_tests.MessageTimelineTests.add

    def test_jst_calendar_boundaries_old_parent_and_future(self):
        self.now = datetime(2026, 12, 10, 2, tzinfo=timezone.utc)
        before = self.add(-661)
        midnight = self.add(-660)
        old = self.add(-10000)
        self.add(-1, parent=old.id)
        future = self.add(13*60)
        with patch('message_timeline.local_today', return_value=date(2026,12,10)):
            page = timeline_batch(self.session, period='1')
        self.assertEqual([e.id for e in page.entries], [old.id, midnight.id])
        self.assertEqual(page.total, 2)
        self.assertNotIn(before.id, [e.id for e in page.entries])
        self.assertNotIn(future.id, [e.id for e in page.entries])

    def test_seven_days_include_today_and_exclude_previous_calendar_day(self):
        self.now = datetime(2026,12,10,2,tzinfo=timezone.utc)
        cutoff = -(6*24+11)*60
        included = self.add(cutoff)
        self.add(cutoff-1)
        with patch('message_timeline.local_today', return_value=date(2026,12,10)):
            self.assertEqual([e.id for e in timeline_batch(self.session,period='7').entries], [included.id])

    def test_period_cursor_keeps_date_and_snapshot_across_midnight(self):
        self.now = datetime(2026,12,10,2,tzinfo=timezone.utc)
        expected = [self.add(-i).id for i in range(65)]
        with patch('message_timeline.local_today', return_value=date(2026,12,10)):
            first = timeline_batch(self.session, period='1')
        self.add(10, parent=expected[55])
        got=[e.id for e in first.entries]
        cursor=first.next_cursor
        with patch('message_timeline.local_today', return_value=date(2026,12,11)):
            while cursor:
                page=timeline_batch(self.session,cursor,period='1')
                got.extend(e.id for e in page.entries)
                self.assertEqual(page.total,65)
                cursor=page.next_cursor
        self.assertEqual(got,expected)
        for period in ['all','7','30']:
            with self.assertRaises(ValueError):
                timeline_page(self.session,first.next_cursor,period=period)

    def test_period_and_query_are_both_bound_and_invalid_values_rejected(self):
        self.now=datetime(2026,12,10,2,tzinfo=timezone.utc)
        for i in range(3):self.add(-i)
        with patch('message_timeline.local_today',return_value=date(2026,12,10)):
            page=timeline_batch(self.session,period='7',search='連絡',limit=1)
        with self.assertRaises(ValueError):timeline_page(self.session,page.next_cursor,period='7',search='')
        for period in ['0','31','week','-1','']:
            with self.assertRaises(ValueError):timeline_page(self.session,period=period)

    def test_revision_detects_replies_and_deletions_without_writing(self):
        parent=self.add(-10)
        before=timeline_revision(self.session)
        before_parent=timeline_revision(self.session,parent.id)
        reply=self.add(0,parent=parent.id)
        after=timeline_revision(self.session)
        self.assertNotEqual(before,after)
        self.assertNotEqual(before_parent,timeline_revision(self.session,parent.id))
        reply.deleted_at=self.now;self.session.add(reply);self.session.commit()
        self.assertNotEqual(after,timeline_revision(self.session))
        before_records=[m.model_dump() for m in self.session.exec(select(Message)).all()]
        timeline_batch(self.session)
        self.assertEqual(before_records,[m.model_dump() for m in self.session.exec(select(Message)).all()])


class TimelineStaffOrganizationTests(unittest.TestCase):
    setUp=staff_tests.StaffRoomRouterTests.setUp
    tearDown=staff_tests.StaffRoomRouterTests.tearDown
    _create_message=staff_tests.StaffRoomRouterTests._create_message

    def test_paginated_html_has_all_history_search_and_validated_period(self):
        for i in range(65):
            self._create_message(room_id=self.room_a_id,body='遠足 '+str(i))
        response=self.client.get('/staff-rooms/')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.text.count('<article id="list-message-'),30)
        cursor=re.search(r'data-cursor="([^"]+)"',response.text)[1]
        page=self.client.get('/staff-rooms/partials/timeline',params={'cursor':cursor})
        self.assertEqual(page.text.count('<article id="list-message-'),30)
        found=self.client.get('/staff-rooms/partials/timeline?q=遠足%200')
        self.assertIn('遠足 0',found.text)
        self.assertEqual(self.client.get('/staff-rooms/?period=bad').status_code,422)

    def test_native_post_reply_delete_keep_permissions_and_return_ids(self):
        headers={'HX-Request':'true','X-Timeline-Client':'1'}
        posted=self.client.post('/staff-rooms/messages',data={'body':'全文の投稿'},headers=headers)
        self.assertEqual(posted.status_code,200)
        parent=posted.json()['message_id']
        reply=self.client.post(f'/staff-rooms/threads/{parent}/replies',data={'body':'返信'},headers=headers)
        self.assertEqual(reply.status_code,200)
        reply_id=reply.json()['message_id']
        self.current_user=StaffUser(role=Role.VIEW_ONLY,name='閲覧職員')
        self.assertEqual(self.client.post('/staff-rooms/messages',data={'body':'拒否'},headers=headers).status_code,403)
        self.assertEqual(self.client.post(f'/staff-rooms/threads/{parent}/replies',data={'body':'拒否'},headers=headers).status_code,403)
        self.assertEqual(self.client.post(f'/staff-rooms/messages/{reply_id}/delete',headers=headers).status_code,403)
        self.current_user=StaffUser(role=Role.ADMIN,name='管理者')
        deleted=self.client.post(f'/staff-rooms/messages/{parent}/delete',headers=headers)
        self.assertEqual(deleted.json()['parent_id'],parent)
        detail=self.client.get(f'/staff-rooms/threads/{parent}',headers=headers)
        self.assertIn('data-thread-deleted="true"',detail.text)
        self.assertIn('返信',detail.text)

    def test_status_metadata_authentication_and_thread_validation(self):
        parent=self._create_message(room_id=self.room_a_id,body='連絡')
        reply=self._create_message(room_id=self.room_a_id,body='返信',parent_message_id=parent)
        response=self.client.get('/staff-rooms/status',params={'parent_id':parent})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertNotIn('body',response.json())
        self.assertEqual(self.client.get('/staff-rooms/status',params={'parent_id':reply}).status_code,404)
        self.app.dependency_overrides.pop(staff_rooms.get_current_staff_user)
        for url in ['/staff-rooms/status',f'/staff-rooms/partials/message/{parent}','/staff-rooms/partials/timeline']:
            self.assertEqual(self.client.get(url).status_code,401)


class TimelineKioskOrganizationTests(unittest.TestCase):
    setUp=kiosk_tests.ClassKioskTests.setUp
    tearDown=kiosk_tests.ClassKioskTests.tearDown
    post=kiosk_tests.ClassKioskTests.post
    issue=kiosk_tests.ClassKioskTests.issue

    def test_period_includes_old_parent_reply_and_validates_cursor(self):
        from time_utils import utc_now
        now=utc_now()
        with Session(self.engine) as session:
            for i in range(35):
                parent=Message(room_id=1,author_name='確認用',body='古い投稿',created_at=now-timedelta(days=40))
                session.add(parent);session.flush()
                session.add(Message(room_id=1,parent_message_id=parent.id,author_name='確認用',body='今日の返信',created_at=now))
            session.commit()
        response=self.client.get('/class-kiosk/api/messages/page?period=1&q=今日')
        self.assertEqual(response.status_code,200)
        page=response.json()
        self.assertEqual((len(page['messages']),page['total']),(30,35))
        cursor=page['next_cursor']
        final=self.client.get('/class-kiosk/api/messages/page',params={'period':'1','q':'今日','cursor':cursor})
        self.assertEqual(len(final.json()['messages']),5)
        self.assertEqual(self.client.get('/class-kiosk/api/messages/page',params={'period':'7','q':'今日','cursor':cursor}).status_code,422)
        self.assertEqual(self.client.get('/class-kiosk/api/messages/page?period=31').status_code,422)

    def test_status_is_metadata_only_no_store_and_requires_registered_device(self):
        from fastapi.testclient import TestClient
        with Session(self.engine) as session:
            parent=Message(room_id=1,author_name='確認用',body='非公開の本文')
            session.add(parent);session.commit();session.refresh(parent);parent_id=parent.id
        url=f'/class-kiosk/api/messages/status?parent_id={parent_id}'
        response=self.client.get(url)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertNotIn('非公開の本文',response.text)
        self.assertFalse(response.json()['thread_deleted'])
        with TestClient(self.app,base_url='https://testserver',client=('127.0.0.1',50000)) as anonymous:
            self.assertEqual(anonymous.get(url).status_code,401)
        self.post('/settings/class-kiosk/devices/1/revoke',{})
        self.assertEqual(self.client.get(url).status_code,401)
