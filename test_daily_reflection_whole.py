"""Verify daily reflection reference content without changing approval or stored data."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import unittest
from uuid import uuid4

from lxml import html
from sqlmodel import Session, select
from models import User

from plan_docs.contracts import DocumentStatus, DocumentType, Role
from plan_docs.db_models import PlanDocumentAction, PlanDocumentRow, PlanExecutionChangeRow
from plan_docs.db_models import PlanReflectionReviewRow, PlanReflectionNotificationRow
from plan_docs.models import PlanDocument, PlanSchedule, ScheduleColumn, ScheduleRow, ScheduleCell, SectionBlock
from plan_docs.store import SqlModelDocumentRepository
import test_reflection_reviews as fixtures


class DailyReflectionWholeTests(unittest.TestCase):
    setUp = fixtures.ReflectionReviewTests.setUp
    tearDown = fixtures.ReflectionReviewTests.tearDown
    actors = fixtures.ReflectionReviewTests.actors
    post = fixtures.ReflectionReviewTests.post
    saved_period = fixtures.ReflectionReviewTests.saved_period

    def daily(self):
        self.actors()
        columns=[ScheduleColumn(k,t) for k,t in [('children','子どもの様子'),('support','保育士の援助'),('considerations','配慮事項')]]
        rows=[ScheduleRow(row_key=f'row-{i}',label=f'活動 {i+1}',order=i,start_time='9:00' if i==0 else '',
              cells={c.key:ScheduleCell(body=f'{c.title} {i+1}\n  入力した字下げ',needs_confirmation=i==1,
                  editor_note='確認メモ\n次の行') for c in columns}) for i in range(22)]
        with Session(self.engine) as session:
            repo=SqlModelDocumentRepository(session)
            document=repo.create(PlanDocument(id=0,document_type=DocumentType.DAILY_PLAN,
                title='全体を確認する日案',status=DocumentStatus.APPROVED,nursery_ref=self.editor.nursery_ref,
                classroom_ref='A組',actor_ref=self.editor.actor_ref,owner_name=self.editor.name,
                target_date='2026-12-01',school_year=2026,confirmation_items=['容器の位置を確認する'],
                sections=[SectionBlock(k,t,b,[],['入力']) for k,t,b in [
                  ('daily_goal','ねらい','友だちと気づきを伝える。'),('daily_content','内容','自然の素材で遊ぶ。'),
                  ('daily_notes','引継ぎ','次の担当者へ伝える。')]],
                schedule=PlanSchedule(layout='daily_timeline',columns=columns,rows=rows)))
            session.add(PlanDocumentAction(document_id=document.id,document_type='daily_plan',action='approved',actor_ref=self.admin.actor_ref,
                actor_name=self.admin.name,comment='計画の承認コメント'))
            session.add(PlanExecutionChangeRow(document_id=document.id,base_revision_id=repo.head(document.id).current_revision_id,
                approval_state_at_change='approved',reason_code='weather',reason_note='雨で滑りやすくなったため',
                impact_level='significant',before_snapshot={'row_key':'row-0','label':'園庭遊び','start_time':'9:00',
                    'cells':{'children':{'body':'園庭で遊ぶ'}}},after_snapshot={'heading':'保育室で素材遊び','time_label':'9:00','details':'室内で遊ぶ\n  入力した空白'},
                changed_at=datetime(2026,12,1,1,0,tzinfo=timezone.utc),recorded_by=self.editor.actor_ref,
                confirmation_status='pending'))
            session.commit()
            self.document_id=document.id
        self.confirm_url=f'/plans/documents/{self.document_id}/reflections/-1/confirm'
        return self.document_id

    def request_review(self, body='依頼時の振り返り\n  次への問い'):
        result=self.saved_period(self.document_id,period=-1,values=[body]).json()['-1']
        return self.post(f'/plans/documents/{self.document_id}/reflections/-1/request',303,
                         data={'version':result['version']}).headers['location']

    def test_execution_actor_names_on_detail_confirmation_and_review_preserve_refs(self):
        self.daily(); review_url=self.request_review()
        recorder_name='過去の担当 <img src=x onerror=alert(1)>'
        with Session(self.engine) as session:
            recorder=session.get(User,self.editor.user_id)
            recorder.display_name=recorder_name;recorder.is_active=False;session.add(recorder)
            change=session.exec(select(PlanExecutionChangeRow)).one()
            change.confirmed_by=self.admin.actor_ref;change.confirmation_status='confirmed'
            change.confirmed_at=datetime(2026,12,1,2,0,tzinfo=timezone.utc)
            session.add(change);session.commit();session.refresh(change)
            before=deepcopy(change.model_dump())
        # The current viewer differs from the historical recorder.
        self.user=self.admin
        for url in (f'/plans/documents/{self.document_id}',self.confirm_url,review_url):
            with self.subTest(url=url):
                response=self.client.get(url);self.assertEqual(response.status_code,200)
                tree=html.fromstring(response.text)
                notes=tree.xpath('//p')
                recorded=[p for p in notes if '記録者:' in p.text_content()]
                confirmed=[p for p in notes if '確認済み:' in p.text_content()]
                self.assertEqual(len(recorded),1);self.assertEqual(len(confirmed),1)
                self.assertIn('記録者: '+recorder_name,recorded[0].text_content())
                self.assertIn('確認済み: '+self.admin.name,confirmed[0].text_content())
                self.assertEqual(recorded[0].xpath('.//img'),[])
                self.assertNotIn(self.editor.actor_ref,recorded[0].text_content())
                self.assertNotIn(self.admin.actor_ref,confirmed[0].text_content())
        response=self.client.get(f'/plans/api/daily/{self.document_id}/execution-changes')
        self.assertEqual(response.status_code,200)
        item=response.json()['items'][0]
        self.assertEqual(item['recorded_by'],self.editor.actor_ref)
        self.assertEqual(item['confirmed_by'],self.admin.actor_ref)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(PlanExecutionChangeRow)).one().model_dump(),before)

    def test_unresolved_execution_actor_names_do_not_expose_internal_refs(self):
        self.daily();review_url=self.request_review();self.user=self.admin
        for missing in (f'staff:{uuid4()}','staff:invalid','legacy-actor',''):
            with self.subTest(actor=missing):
                with Session(self.engine) as session:
                    change=session.exec(select(PlanExecutionChangeRow)).one()
                    change.recorded_by=missing;change.confirmed_by=missing
                    change.confirmation_status='confirmed';session.add(change);session.commit()
                for url in (f'/plans/documents/{self.document_id}',self.confirm_url,review_url):
                    response=self.client.get(url);self.assertEqual(response.status_code,200)
                    notes=html.fromstring(response.text).xpath('//p')
                    recorded=[p.text_content() for p in notes if '記録者:' in p.text_content()]
                    confirmed=[p.text_content() for p in notes if '確認済み:' in p.text_content()]
                    self.assertEqual(len(recorded),1);self.assertEqual(len(confirmed),1)
                    self.assertIn('記録者: 不明',recorded[0]);self.assertIn('確認済み: 不明',confirmed[0])

    def test_confirmation_and_review_include_every_row_and_read_only_changes(self):
        self.daily()
        self.saved_period(self.document_id,period=-1,values=['当日の振り返り'])
        for role in (self.editor,self.admin):
            self.user=role
            response=self.client.get(self.confirm_url)
            self.assertEqual(response.status_code,200)
            tree=html.fromstring(response.text)
            self.assertEqual(len(tree.xpath('//*[@id="whole-plan"]//tbody/tr')),22)
            self.assertEqual(len(tree.xpath('//*[@id="whole-plan"]//tbody/tr[1]/td')),3)
            self.assertEqual(tree.xpath('//span[@class="daily-print-cell-body"]')[0].text,'子どもの様子 1\n  入力した字下げ')
            for value in ('ねらい','内容','引継ぎ','容器の位置','事後確認待ち','園庭遊び','保育室で素材遊び',self.admin.name):
                self.assertIn(value,response.text)
            self.assertEqual(tree.xpath('//*[@id="whole-plan" or @id="execution"]//form'),[])
            self.assertIn('daily-reflection-whole.css?v=',response.text)
        self.user=self.editor
        # The saved version above is 1; request the exact confirmed version.
        url=self.post(f'/plans/documents/{self.document_id}/reflections/-1/request',303,data={'version':1}).headers['location']
        self.user=self.admin
        response=self.client.get(url)
        self.assertIn('当日の振り返り',response.text)
        self.assertIn('現在の保存内容',response.text)
        self.assertEqual(len(html.fromstring(response.text).xpath('//*[@id="whole-plan"]//tbody/tr')),22)
        self.assertIn('差戻し理由',self.post(url,422,data={'action':'return'}).text)
        self.assertIn('id="whole-plan"',self.post(url,422,data={'action':'return'}).text)

    def test_current_plan_and_historical_reflection_are_distinct_and_read_only(self):
        self.daily();url=self.request_review()
        self.user=self.admin;self.post(url,303,data={'action':'approve','comment':'初回の判断'})
        self.post(url,303,data={'action':'cancel_approval','reason':'観察内容を追記するため'})
        self.user=self.editor
        with Session(self.engine) as session:
            repo=SqlModelDocumentRepository(session)
            row=session.get(PlanDocumentRow,self.document_id)
            row.title='2026-11-30 日案（A組）';row.status='draft'
            row.sections=[{**s, 'body':'現在の計画内容'} if s['section_key']=='daily_content' else s for s in row.sections]
            session.add(row)
            session.add(PlanDocumentAction(document_id=self.document_id,document_type='daily_plan',action='reopened',actor_ref=self.admin.actor_ref,
                actor_name=self.admin.name,comment='計画を修正するため'))
            session.commit()
            before=deepcopy(session.exec(select(PlanReflectionReviewRow)).one().snapshot)
            head_before=repo.head(self.document_id).model_dump()
            notes_before=[n.model_dump() for n in session.exec(select(PlanReflectionNotificationRow)).all()]
        self.saved_period(self.document_id,period=-1,version=4,values=['新しい振り返り'])
        self.user=self.admin
        response=self.client.get(url);self.assertEqual(response.status_code,200)
        tree=html.fromstring(response.text)
        self.assertIn('依頼時の振り返り',tree.xpath('//div[@class="reflection-review-values"]')[0].text_content())
        self.assertNotIn('新しい振り返り',response.text)
        self.assertIn('現在の計画内容',response.text)
        self.assertIn('2026-12-01 日案（A組）',response.text)
        self.assertNotIn('2026-11-30 日案（A組）',response.text)
        stamp=tree.xpath('//*[contains(@class,"report-sheet__approval")]')[0].text_content()
        self.assertIn('再承認が必要',stamp);self.assertNotIn('承認者:',stamp)
        self.assertEqual(tree.xpath('//button[@name="action"]'),[])
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(PlanReflectionReviewRow)).one().snapshot,before)
            self.assertEqual(SqlModelDocumentRepository(session).head(self.document_id).model_dump(),head_before)
            self.assertEqual([n.model_dump() for n in session.exec(select(PlanReflectionNotificationRow)).all()],notes_before)

    def test_scope_viewer_and_escaping(self):
        self.daily();url=self.request_review('<script>untrusted reflection</script>')
        with Session(self.engine) as session:
            row=session.get(PlanDocumentRow,self.document_id);row.title='<img src=x onerror=alert(1)>';session.add(row);session.commit()
        self.user=replace(self.editor,role=Role.VIEW_ONLY)
        response=self.client.get(url);self.assertEqual(response.status_code,200)
        tree=html.fromstring(response.text)
        self.assertEqual(tree.xpath('//*[@id="whole-plan"]//img'),[])
        self.assertIn('&lt;script&gt;untrusted reflection',response.text)
        self.assertEqual(tree.xpath('//button[@name="action"]'),[])
        self.post(url,403,data={'action':'approve'})
        self.user=replace(self.admin,nursery_ref='別園');self.assertEqual(self.client.get(url).status_code,404)
        self.user=replace(self.editor,classroom_refs=('B組',));self.assertEqual(self.client.get(url).status_code,403)

    def test_annual_review_does_not_include_daily_report_or_styles(self):
        self.actors()
        boot=fixtures.ReflectionReviewTests.save(self,fixtures.ReflectionReviewTests.payload(self,fixtures.ReflectionReviewTests.preview(self)))
        self.saved_period(boot['document_id'])
        response=self.client.get(f"/plans/documents/{boot['document_id']}/reflections/0/confirm")
        self.assertEqual(response.status_code,200)
        self.assertNotIn('id="whole-plan"',response.text)
        self.assertNotIn('daily-reflection-whole.css',response.text)

    preview=fixtures.ReflectionReviewTests.preview
    payload=fixtures.ReflectionReviewTests.payload
