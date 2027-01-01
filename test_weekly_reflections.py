"""Independent weekly reflection approval with isolated SQLite and fictional staff."""
from copy import deepcopy
from dataclasses import replace
import unittest

from lxml import html
from sqlmodel import Session, select

from plan_docs.contracts import Role
from plan_docs.db_models import PlanDocumentRow, PlanDocumentHeadRow, PlanRevisionRow, PlanDocumentAction
from plan_docs.db_models import PlanReflectionDraftRow as Draft, PlanReflectionReviewRow as Review
from plan_docs.db_models import PlanReflectionNotificationRow as Notification
from plan_docs.services import reflection_reviews as service
from plan_docs.store import SqlModelDocumentRepository
import test_weekly_library as weekly
import test_reflection_reviews as reflections


class WeeklyReflectionTests(unittest.TestCase):
    setUp = weekly.WeeklyLibraryTests.setUp
    tearDown = weekly.WeeklyLibraryTests.tearDown
    context = weekly.WeeklyLibraryTests.context
    payload = weekly.WeeklyLibraryTests.payload
    save = weekly.WeeklyLibraryTests.save
    actors = reflections.ReflectionReviewTests.actors
    post = reflections.ReflectionReviewTests.post

    def seed(self, age=1, status='approved', legacy='以前の反省'):
        if not hasattr(self, 'editor'):
            self.actors()
        p = self.payload(self.context(age=age).json())
        p['items'][0]['sheet'].update(aim='計画のねらい', reflection=legacy)
        p['items'][0]['sheet']['context']['family_context'] = '家庭との連携'
        result = self.save(p)
        self.assertEqual(result.status_code, 200, result.text)
        r = result.json()['records'][3]
        with Session(self.engine) as session:
            row = session.get(PlanDocumentRow, r['document_id'])
            row.status = status
            session.add(row); session.commit()
        return r['document_id']

    def saved(self, doc, text='新しい反省', version=0, status=200):
        return self.post(f'/plans/documents/{doc}/reflections', status,
                         json={'entries': [{'period': -2, 'values': [text], 'version': version}]})

    def request(self, doc, version=1, status=303, lock=None):
        if lock is None:
            with Session(self.engine) as session:
                lock = SqlModelDocumentRepository(session).lock_version(doc)
        return self.post(f'/plans/documents/{doc}/reflections/-2/request', status,
                         data={'version': version, 'plan_lock_version': lock})

    def stored_plan(self, doc):
        with Session(self.engine) as session:
            return [deepcopy(session.get(PlanDocumentRow, doc).model_dump()),
                    session.exec(select(PlanDocumentHeadRow).where(PlanDocumentHeadRow.document_id == doc)).one().model_dump(),
                    [deepcopy(r.model_dump()) for r in session.exec(select(PlanRevisionRow).where(PlanRevisionRow.document_id == doc)).all()],
                    [r.model_dump() for r in session.exec(select(PlanDocumentAction).where(PlanDocumentAction.document_id == doc)).all()]]

    def test_all_six_ages_save_after_plan_approval_without_changing_plan(self):
        for age in range(6):
            doc = self.seed(age)
            before = self.stored_plan(doc)
            c = self.context(age=age).json()['records'][3]
            self.assertFalse(c['editable']); self.assertTrue(c['reflection_editable'])
            self.assertEqual(c['reflection']['values'], ['以前の反省'])
            self.saved(doc, f'{age}歳の評価\n  次週へ')
            self.assertEqual(self.context(age=age).json()['records'][3]['reflection']['values'], [f'{age}歳の評価\n  次週へ'])
            self.assertEqual(before, self.stored_plan(doc))
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Review)).all(), [])
            self.assertEqual(session.exec(select(Notification)).all(), [])

    def test_draft_review_and_returned_plans_also_allow_independent_reflections(self):
        for age, status in enumerate(('draft', 'in_review', 'rejected')):
            doc = self.seed(age, status)
            before = self.stored_plan(doc)
            self.saved(doc); self.request(doc)
            self.assertEqual(before, self.stored_plan(doc))

    def test_full_approval_cycle_keeps_history_notifications_and_reference_plan(self):
        doc = self.seed(); before = self.stored_plan(doc)
        self.saved(doc, '依頼時の文章 <b>そのまま表示</b>')
        confirm = self.client.get(f'/plans/documents/{doc}/reflections/-2/confirm')
        self.assertEqual(confirm.status_code, 200, confirm.text)
        self.assertIn('計画のねらい', confirm.text); self.assertIn('家庭との連携', confirm.text)
        self.assertIn('&lt;b&gt;', confirm.text)
        url = self.request(doc).headers['location']
        self.assertEqual(self.request(doc).headers['location'], url)
        self.saved(doc, '上書き禁止', version=2, status=409)
        self.post(url, 403, data={'action': 'approve'})
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Review)).all()), 1)
            queue, notes = service.portal_items(session, self.admin.user_id, self.admin.nursery_ref, True)
            self.assertEqual(len(queue), 1); self.assertEqual(len(notes), 1)
        self.user = self.admin
        self.post(url, 422, data={'action': 'return'})
        self.post(url, 303, data={'action': 'return', 'comment': '具体的な姿を追記'})
        c = self.context(age=1).json()['records'][3]['reflection']
        self.assertEqual(c['comment'], '具体的な姿を追記')
        self.user = self.editor
        self.saved(doc, '修正した文章', c['version'])
        version = self.context(age=1).json()['records'][3]['reflection']['version']
        newer = self.request(doc, version).headers['location']
        self.user = self.admin; self.post(newer, 303, data={'action': 'approve'})
        self.user = self.editor; self.post(newer, 303, data={'action': 'revise'})
        c = self.context(age=1).json()['records'][3]['reflection']
        self.saved(doc, '再修正した文章', c['version'])
        self.assertEqual(before, self.stored_plan(doc))
        old = self.client.get(newer)
        self.assertIn('修正した文章', old.text); self.assertNotIn('再修正した文章', old.text)
        self.assertEqual(html.fromstring(old.text).xpath('//button[@name="action"]'), [])
        with Session(self.engine) as session:
            row = session.get(PlanDocumentRow, doc)
            row.weekly_sheet = deepcopy(row.weekly_sheet) | {'aim': '後日の別計画'}
            session.add(row); session.commit()
        old = self.client.get(newer)
        self.assertIn('計画のねらい', old.text); self.assertNotIn('後日の別計画', old.text)
        self.assertIn('依頼時の保存内容', old.text)

    def test_withdrawal_is_scoped_and_preserves_text(self):
        doc = self.seed(); self.saved(doc)
        url = self.request(doc).headers['location']
        self.user = replace(self.editor, actor_ref='staff:other')
        self.post(url, 403, data={'action': 'withdraw'})
        self.user = self.editor
        result = self.post(url, 303, data={'action': 'withdraw'})
        self.assertIn('/weekly-library?', result.headers['location'])
        c = self.context(age=1).json()['records'][3]['reflection']
        self.assertEqual(c['values'], ['新しい反省']); self.assertFalse(c['locked'])
        self.user = self.admin
        self.post(url, 409, data={'action': 'approve'})

    def test_old_versions_conflict_and_blank_or_invalid_payloads_do_not_request(self):
        doc = self.seed(); self.saved(doc, '')
        self.request(doc, status=422)
        self.saved(doc, '先に保存した内容', 1)
        self.saved(doc, '古いタブから上書き', 1, 409)
        self.request(doc, version=1, status=409)
        self.saved(doc, 'x'*20001, 2, 422)
        for period in (-1, 0, -3):
            response = self.client.post(f'/plans/documents/{doc}/reflections', json={'entries': [{'period': period, 'values': ['不正'], 'version': 0}]})
            self.assertIn(response.status_code, (404, 422))
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Review)).all(), [])
            self.assertEqual(session.exec(select(Draft)).one().values, ['先に保存した内容'])

    def test_changed_reference_plan_requires_reconfirmation(self):
        doc = self.seed(status='draft'); self.saved(doc)
        c = self.context(age=1).json(); lock = c['records'][3]['lock_version']
        p = self.payload(c); p['items'][0]['sheet']['aim'] = '確認後の計画更新'
        self.assertEqual(self.save(p).status_code, 200)
        response = self.request(doc, lock=lock, status=409)
        self.assertIn('確認後の計画更新', response.text)
        self.assertIn('新しい反省', response.text)
        self.assertIn('管理者へ承認を依頼', response.text)
        self.request(doc)

    def test_plan_save_never_overwrites_independent_draft_and_rejects_old_editor(self):
        doc = self.seed(status='draft'); c = self.context(age=1).json()
        self.saved(doc, '別の職員の反省')
        p = self.payload(c); p['items'][0]['sheet']['aim'] = '計画だけ変更'
        result = self.save(p); self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['records'][3]['reflection']['values'], ['別の職員の反省'])
        p = self.payload(result.json()); p['items'][0]['sheet']['reflection'] = '古い編集画面の反省'
        before = self.stored_plan(doc)
        self.assertEqual(self.save(p).status_code, 409)
        self.assertEqual(before, self.stored_plan(doc))

    def test_scope_permissions_archive_and_csrf(self):
        doc = self.seed(); before = self.stored_plan(doc)
        for user, status in ((replace(self.editor, nursery_ref='別園'),404),
                             (replace(self.editor, classroom_refs=('B組',)),403),
                             (replace(self.editor, role=Role.VIEW_ONLY),403)):
            self.user = user; self.saved(doc, status=status)
        self.user = self.editor
        token = self.client.headers.pop('X-CSRF-Token')
        self.saved(doc, status=403)
        self.client.headers['X-CSRF-Token'] = token
        self.assertEqual(before, self.stored_plan(doc))
        with Session(self.engine) as session:
            row = session.get(PlanDocumentRow, doc); row.status = 'archived'; session.add(row); session.commit()
        self.saved(doc, status=409); self.request(doc, status=409)
        self.assertFalse(self.context(age=1).json()['records'][3]['reflection_editable'])

    def test_read_only_views_print_latest_reflection_without_changing_stored_plan(self):
        doc = self.seed(); self.saved(doc, '印刷する反省\n  字下げ'); before = self.stored_plan(doc)
        response = self.client.get(f'/plans/documents/{doc}')
        self.assertEqual(response.status_code, 200, response.text)
        tree = html.fromstring(response.text)
        report = tree.xpath('//*[contains(@class,"weekly-report")]')[0].text_content()
        self.assertIn('印刷する反省\n  字下げ', report); self.assertIn('反省：下書き', report)
        self.assertNotIn('以前の反省', report)
        payload = self.client.get(f'/plans/api/documents/{doc}').json()
        self.assertEqual(payload['reflection']['values'], ['印刷する反省\n  字下げ'])
        self.assertEqual(before, self.stored_plan(doc))

    def test_empty_context_does_not_create_reflection_or_plan(self):
        c = self.context().json()
        self.assertTrue(all(r['reflection']['version'] == 0 for r in c['records']))
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Draft)).all(), [])
            self.assertEqual(session.exec(select(PlanDocumentRow)).all(), [])
