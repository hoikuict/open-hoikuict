"""Withdrawal boundaries, retained text, immutable review snapshots and stale editors."""
from copy import deepcopy
from datetime import date
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from sqlmodel import Session, select

from models import Child
from plan_docs.contracts import DocumentStatus
from plan_docs.db_models import PlanRevisionRow
from plan_docs.services.monthly_merge import wire_cell
from plan_docs.store import SqlModelDocumentRepository
import test_monthly_library as fixtures


class MonthlyWithdrawalTests(TestCase):
    def setUp(self):
        self.f = fixtures.MonthlyLibraryTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)

    def context(self, **kwargs):
        response = self.f.context(**kwargs)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def save(self, context, fields=None, *, merged=True):
        values = context['sheet']['fields'] if fields is None else fields
        payload = self.f.payload(context, {k: wire_cell(v) for k, v in values.items()})
        if merged:
            payload['base_token'] = context['base_token']
        return self.f.save(payload)

    def saved(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def withdraw(self, value=date(2026, 9, 30), child_id=1):
        with Session(self.f.engine) as session:
            child = session.get(Child, child_id)
            child.withdrawal_date = value
            session.add(child)
            session.commit()

    def seed(self, complete=False):
        c = self.context()
        fields = {item['key']: {'body': '計画本文'} for item in c['review_fields']} if complete else {}
        fields['child:1:life'] = {'body': '保持する固有の文章', 'origins': [{'source_key': 'fixture', 'phrase_id': 1}]}
        return self.saved(self.save(c, fields))

    def snapshot(self, document_id):
        with Session(self.f.engine) as session:
            repo = SqlModelDocumentRepository(session)
            return (deepcopy(repo.get(document_id).monthly_sheet), repo.head(document_id).model_dump(),
                    [r.model_dump() for r in session.exec(select(PlanRevisionRow)).all()])

    def request(self, c, status='in_review'):
        return self.f.client.post(f"/plans/documents/{c['document_id']}/status", headers={'Accept': 'application/json'},
                                  data={'status': status, 'lock_version': c['lock_version']})

    def test_saved_draft_reconciles_without_writing_and_keeps_source(self):
        c = self.seed()
        before = self.snapshot(c['document_id'])
        self.withdraw()
        updated = self.context()
        self.assertEqual([ch['ref'] for ch in updated['sheet']['children']], ['child:2'])
        self.assertEqual(updated['sheet']['withdrawn_children'][0]['withdrawal_date'], '2026-09-30')
        self.assertEqual(updated['sheet']['fields'], c['sheet']['fields'])
        self.assertFalse(any(item['key'].startswith('child:1:') for item in updated['review_fields']))
        self.assertEqual(before, self.snapshot(c['document_id']))
        for merged in (True, False):
            with patch.dict('os.environ', {'HOIKU_MONTHLY_LIBRARY_SOURCES': '{}'}):
                updated = self.saved(self.save(updated, merged=merged))
            self.assertEqual(updated['sheet']['fields']['child:1:life'], c['sheet']['fields']['child:1:life'])

    def test_midmonth_end_and_first_day_are_inclusive_for_all_infant_ages(self):
        for age in range(3):
            c = self.saved(self.save(self.context(age=age), {}))
            for withdrawal in (date(2026, 10, 1), date(2026, 10, 15), date(2026, 10, 31)):
                self.withdraw(withdrawal)
                self.assertEqual(len(self.context(age=age)['sheet']['children']), 2)
            self.withdraw(date(2026, 9, 30))
            self.assertEqual(len(self.context(age=age)['sheet']['children']), 1)
            self.assertEqual(self.context(age=age)['document_id'], c['document_id'])
            self.withdraw(None)

    def test_new_sheet_still_excludes_before_month_and_group_unchanged(self):
        self.withdraw()
        self.assertEqual([c['ref'] for c in self.context()['sheet']['children']], ['child:2'])
        self.assertNotIn('withdrawn_children', self.context()['sheet'])
        for age in range(3, 6):
            self.assertEqual(self.context(age=age)['sheet']['children'], [])
            self.assertNotIn('withdrawn_children', self.context(age=age)['sheet'])

    def test_saved_text_restores_when_withdrawal_is_cancelled_or_corrected(self):
        c = self.seed()
        self.withdraw()
        retired = self.saved(self.save(self.context()))
        for value in (None, date(2026, 10, 1)):
            self.withdraw(value)
            restored = self.context()
            self.assertEqual(len(restored['sheet']['children']), 2)
            self.assertNotIn('withdrawn_children', restored['sheet'])
            self.assertEqual(restored['sheet']['fields'], c['sheet']['fields'])
            self.assertTrue(any(item['key'] == 'child:1:play' for item in restored['review_fields']))
        self.assertEqual(retired['sheet']['fields'], c['sheet']['fields'])

    def test_class_transfer_does_not_delete_historical_member(self):
        c = self.seed()
        with Session(self.f.engine) as session:
            child = session.get(Child, 1); child.classroom_id = 2
            session.add(child); session.commit()
        self.assertEqual(len(self.context()['sheet']['children']), 2)
        self.assertEqual(self.context()['sheet']['fields'], c['sheet']['fields'])

    def test_direct_review_persists_roster_with_revision_and_all_retired_can_submit(self):
        c = self.seed()
        self.withdraw(); self.withdraw(child_id=2)
        c = self.saved(self.save(c, c['sheet']['fields'] | {'common:goal': {'body': '目標'}, 'common:home': {'body': '連携'}}))
        self.assertEqual(c['sheet']['children'], [])
        # Direct status endpoint rechecks the roster without requiring an intermediate edit save.
        response = self.request(c)
        self.assertEqual(response.status_code, 200, response.text)
        reviewed = self.context()
        stored, head, _ = self.snapshot(c['document_id'])
        self.assertEqual(reviewed['sheet'], stored)
        with Session(self.f.engine) as session:
            self.assertEqual(session.get(PlanRevisionRow, head['current_revision_id']).snapshot['monthly_sheet'], stored)
        self.assertEqual(len(stored['withdrawn_children']), 2)
        self.assertEqual(stored['fields']['child:1:life']['body'], '保持する固有の文章')
        self.assertEqual(self.request(reviewed, 'draft').status_code, 200)
        self.assertTrue(self.context()['editable'])

    def test_direct_review_after_roster_change_and_failed_review_atomicity(self):
        c = self.seed(complete=True)
        self.withdraw()
        self.assertEqual(self.request(c).status_code, 200)
        self.assertEqual(len(self.context()['sheet']['children']), 1)
        reviewed = self.context(); self.assertEqual(self.request(reviewed, 'draft').status_code, 200)
        c = self.context(); fields = deepcopy(c['sheet']['fields']);fields.pop('common:home')
        c = self.saved(self.save(c, fields));before = self.snapshot(c['document_id'])
        self.assertEqual(self.request(c).status_code, 422)
        self.assertEqual(self.snapshot(c['document_id']), before)

    def test_in_review_and_approved_snapshots_do_not_follow_later_master_changes(self):
        c = self.seed(complete=True)
        self.assertEqual(self.request(c).status_code, 200)
        reviewed = self.context()
        self.withdraw()
        self.assertEqual(self.context()['sheet'], reviewed['sheet'])
        # Repeated requests must also keep the already submitted roster frozen.
        self.assertEqual(self.request(reviewed).status_code, 200)
        reviewed = self.context()
        self.assertEqual(len(reviewed['sheet']['children']), 2)
        with Session(self.f.engine) as session:
            repo = SqlModelDocumentRepository(session)
            repo.update_status(c['document_id'], DocumentStatus.APPROVED,
                               expected_lock_version=reviewed['lock_version'], actor_ref='admin:fixture')
        self.assertEqual(self.context()['sheet'], reviewed['sheet'])
        payload = {k: reviewed[k] for k in ('document_id', 'classroom_id', 'target_month', 'age')}
        response = self.f.client.post('/plans/monthly-library/export', json=payload | {'kind': 'pdf', 'mode': 'saved'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('保持する固有の文章', response.json()['html'])

    def test_unchanged_stale_editor_can_save_active_text_and_preserve_newer_retired_text(self):
        c = self.seed()
        peer = self.context()
        self.saved(self.save(peer, peer['sheet']['fields'] | {'child:1:life': {'body': '別担当の更新'}}))
        self.withdraw()
        result = self.saved(self.save(c, c['sheet']['fields'] | {'common:home': {'body': '在園児の連携'}}))
        self.assertEqual(result['sheet']['fields']['child:1:life']['body'], '別担当の更新')
        self.assertEqual(result['sheet']['fields']['common:home']['body'], '在園児の連携')

    def test_stale_retired_edit_or_deletion_is_rejected_atomically(self):
        c = self.seed()
        self.withdraw()
        before = self.snapshot(c['document_id'])
        for fields in ({}, {'child:1:life': {'body': '入力中の変更'}}, {'child:1:play': {'body': '未保存の遊び'}}):
            response = self.save(c, fields)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertIn('入力はこの画面に残っています', response.text)
            self.assertEqual(self.snapshot(c['document_id']), before)
        c = self.context()
        for merged in (True, False):
            response = self.save(c, {'child:1:life': {'body': '閲覧欄の改変'}}, merged=merged)
            self.assertEqual(response.status_code, 409)

    def test_legacy_omission_preserves_retired_text_and_unknown_child_is_rejected(self):
        c = self.seed();self.withdraw()
        c = self.saved(self.save(self.context(), {'common:goal': {'body': '下書き'}}, merged=False))
        self.assertEqual(c['sheet']['fields']['child:1:life']['body'], '保持する固有の文章')
        self.assertEqual(self.save(c, c['sheet']['fields'] | {'child:999:life': {'body': '偽の欄'}}).status_code, 422)

    def test_pdf_and_excel_saved_and_current_exclude_retired_without_writes(self):
        c = self.seed(complete=True);self.withdraw();c = self.context();before = self.snapshot(c['document_id'])
        for mode in ('saved', 'current'):
            for kind in ('pdf', 'xlsx'):
                payload = {k: c[k] for k in ('document_id', 'lock_version', 'classroom_id', 'target_month', 'age')}
                payload.update(mode=mode, kind=kind)
                if mode == 'current':
                    payload.update(owner_name=c['owner_name'], fields={k: {'body': v['body']} for k, v in c['sheet']['fields'].items()})
                response = self.f.client.post('/plans/monthly-library/export', json=payload)
                self.assertEqual(response.status_code, 200, response.text[:100] if kind == 'pdf' else '')
                if kind == 'pdf':
                    text = response.json()['html']
                else:
                    with ZipFile(BytesIO(response.content)) as archive:
                        text = archive.read('xl/sharedStrings.xml').decode()
                self.assertNotIn('保持する固有の文章', text)
                self.assertIn('計画本文', text)
        self.assertEqual(before, self.snapshot(c['document_id']))
