import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from message_timeline import timeline_count, timeline_entries, timeline_page
from models import Classroom, Message, MessageAttachment


class TimelineSearchTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.session.add(Classroom(id=1, name='架空クラス'))
        self.session.commit()
        self.now = datetime(2026, 12, 2, 1, tzinfo=timezone.utc)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def add(self, body, *, author='架空職員', parent=None, deleted=False, age=0):
        message = Message(room_id=1, body=body, author_name=author, parent_message_id=parent,
                          created_at=self.now-timedelta(minutes=age), deleted_at=self.now if deleted else None)
        self.session.add(message)
        self.session.commit()
        self.session.refresh(message)
        return message

    def ids(self, query):
        return [e.id for e in timeline_entries(self.session, search=query)]

    def test_normalization_authors_and_literal_metacharacters(self):
        a = self.add('遠足のＡＢＣとｶﾞｰﾃﾞﾝ、100%_完了', author='給食室')
        self.add('別の連絡')
        for query in ['abc', 'ａｂｃ', 'ガーデン', '給食室 遠足', '　遠足　ＡＢＣ　', '%_', '100%_']:
            self.assertEqual(self.ids(query), [a.id], query)
        self.assertEqual(self.ids('100%X'), [])
        self.assertEqual(len(self.ids('　 ')), 2)

    def test_words_must_match_one_message_and_parent_is_returned_once(self):
        parent = self.add('遠足の連絡')
        self.add('持ち物の確認', parent=parent.id)
        self.assertEqual(self.ids('遠足 持ち物'), [])
        first = self.add('遠足の持ち物', parent=parent.id)
        self.add('遠足の持ち物は水筒', parent=parent.id)
        self.add('遠足の持ち物は帽子', parent=parent.id)
        entries = timeline_entries(self.session, search='遠足 持ち物')
        self.assertEqual([e.id for e in entries], [parent.id])
        self.assertEqual(entries[0].search_reply_count, 3)
        self.assertEqual(len(entries[0].search_replies), 2)
        self.assertEqual(entries[0].search_replies[0]['id'], first.id)
        self.assertEqual(timeline_count(self.session, search='遠足'), 1)

    def test_deleted_text_and_attachments_are_not_searchable(self):
        parent = self.add('削除秘密', author='削除作者', deleted=True)
        hidden = self.add('削除秘密', parent=parent.id, deleted=True)
        live = self.add('現在の連絡', parent=parent.id)
        self.session.add(MessageAttachment(message_id=live.id, original_filename='添付秘密.pdf',
                                           storage_path='not-read.pdf', file_size=12, content_type='application/pdf', is_image=False))
        self.session.commit()
        for q in ['削除秘密', '削除作者', '添付秘密']:
            self.assertEqual(self.ids(q), [])
        entry = timeline_entries(self.session, search='現在')[0]
        self.assertEqual(entry.id, parent.id)
        self.assertTrue(entry.is_deleted)
        self.assertEqual([h['id'] for h in entry.search_replies], [live.id])
        self.assertNotIn(hidden.id, [h['id'] for h in entry.search_replies])

    def test_search_pages_keep_snapshot_for_both_matches_and_activity(self):
        for i in range(65):
            parent = self.add('以前の投稿', age=100+i)
            self.add('検索一致', parent=parent.id, age=i)
        nonmatch = self.add('まだ一致しない', age=500)
        expected = self.ids('検索一致')
        first, cursor = timeline_page(self.session, search='検索一致')
        received = [e.id for e in first]
        self.add('検索一致 新着', parent=expected[55], age=-10)
        self.add('検索一致 新着', parent=nonmatch.id, age=-11)
        inserted = self.add('検索一致 新規', age=-12)
        while cursor:
            entries, cursor = timeline_page(self.session, cursor, search='検索一致')
            received.extend(e.id for e in entries)
            self.assertTrue(all('新着' not in h['snippet'] for e in entries for h in e.search_replies))
        self.assertEqual(received, expected)
        self.assertEqual(len(set(received)), 65)
        self.assertEqual(self.ids('検索一致')[:3], [inserted.id, nonmatch.id, expected[55]])

    def test_search_cursor_cannot_be_reused_for_another_query(self):
        for i in range(3):
            self.add('ＡＢＣ 検索', age=i)
        _, cursor = timeline_page(self.session, search='ＡＢＣ', limit=1)
        self.assertEqual(len(timeline_page(self.session, cursor, search='abc', limit=1)[0]), 1)
        for query in ['', '検索', 'abc 検索']:
            with self.assertRaises(ValueError):
                timeline_page(self.session, cursor, search=query)
        _, unfiltered = timeline_page(self.session, limit=1)
        with self.assertRaises(ValueError):
            timeline_page(self.session, unfiltered, search='abc')

    def test_query_limit_read_only_and_no_match(self):
        item = self.add('架空の連絡')
        before = self.session.exec(select(Message)).one().model_dump()
        self.assertEqual(timeline_page(self.session, search='存在しない'), ([], None))
        self.assertEqual(timeline_count(self.session, search='存在しない'), 0)
        self.assertEqual(self.ids('x'*200), [])
        with self.assertRaises(ValueError):
            self.ids('x'*201)
        self.session.refresh(item)
        self.assertEqual(before, item.model_dump())

    def test_search_uses_only_the_supplied_facility_session(self):
        self.add('施設Ａ専用')
        other = create_engine('sqlite://', poolclass=StaticPool)
        try:
            SQLModel.metadata.create_all(other)
            with Session(other) as session:
                session.add(Classroom(id=1, name='別施設'))
                session.add(Message(room_id=1, body='施設Ｂ専用', author_name='別施設職員'))
                session.commit()
                self.assertEqual(timeline_count(session, search='施設Ａ'), 0)
                self.assertEqual(timeline_count(session, search='施設Ｂ'), 1)
            self.assertEqual(self.ids('施設Ｂ'), [])
        finally:
            other.dispose()
