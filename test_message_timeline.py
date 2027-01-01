import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from message_timeline import timeline_count, timeline_entries, timeline_page
from models import Classroom, Message


class MessageTimelineTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.session.add_all([Classroom(id=1, name='ひよこ組'), Classroom(id=2, name='うさぎ組')])
        self.session.commit()
        self.now = datetime(2026, 11, 25, 5, 20, tzinfo=timezone.utc)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def add(self, minutes=0, parent=None, room=1, deleted=False):
        message = Message(room_id=room, author_name='架空職員', body='連絡', parent_message_id=parent,
                          created_at=self.now + timedelta(minutes=minutes),
                          deleted_at=self.now if deleted else None)
        self.session.add(message)
        self.session.commit()
        self.session.refresh(message)
        return message

    def test_reply_promotes_whole_parent_across_rooms_without_writing_parent(self):
        old = self.add(-300)
        recent = self.add(-5, room=2)
        original = old.created_at
        self.add(0, parent=old.id)
        entries = timeline_entries(self.session)
        self.assertEqual([e.id for e in entries], [old.id, recent.id])
        self.assertEqual(entries[0].reply_count, 1)
        self.assertTrue(entries[0].activity_is_reply)
        self.assertEqual(entries[0].created_at, original)
        self.assertEqual(self.session.get(Message, old.id).created_at, original)
        newer = self.add(1)
        self.assertEqual(timeline_entries(self.session)[0].id, newer.id)

    def test_latest_non_deleted_reply_controls_order_but_count_keeps_deleted_replies(self):
        old = self.add(-300)
        other = self.add(-5)
        self.add(-10, parent=old.id)
        newest = self.add(0, parent=old.id)
        self.assertEqual(timeline_entries(self.session)[0].id, old.id)
        newest.deleted_at = self.now
        self.session.add(newest)
        self.session.commit()
        entries = timeline_entries(self.session)
        self.assertEqual([e.id for e in entries], [other.id, old.id])
        self.assertEqual(entries[1].reply_count, 2)
        self.assertEqual(entries[1].activity_at.minute, 10)

    def test_replies_older_than_parent_do_not_move_it_backward_and_ties_use_parent_id(self):
        first = self.add(-1)
        second = self.add(0)
        third = self.add(0)
        self.add(-60, parent=second.id)
        self.add(0, parent=first.id)
        entries = timeline_entries(self.session)
        self.assertEqual([e.id for e in entries], [third.id, second.id, first.id])
        self.assertFalse(entries[1].activity_is_reply)

    def test_reply_window_boundaries_count_before_limit_and_exclude_future(self):
        for minutes in [-180, -181, 1, -179, -10, -9, -8, -7, -6]:
            parent = self.add(-1440)
            self.add(minutes, parent=parent.id)
        args = {'since': self.now - timedelta(hours=3), 'until': self.now}
        self.assertEqual(timeline_count(self.session, **args), 7)
        self.assertEqual(len(timeline_entries(self.session, limit=5, **args)), 5)
        self.assertEqual(timeline_entries(self.session, **args)[-1].activity_at.hour, 2)

    def test_snapshot_pagination_does_not_skip_unread_parent_when_new_reply_arrives(self):
        for i in range(65):
            self.add(-((i * 17) % 23))
        expected = [e.id for e in timeline_entries(self.session)]
        first, cursor = timeline_page(self.session)
        received = [e.id for e in first]
        self.add(1, parent=expected[55])
        inserted = self.add(2)
        while cursor:
            entries, cursor = timeline_page(self.session, cursor)
            received.extend(e.id for e in entries)
        self.assertEqual(received, expected)
        self.assertEqual(len(received), len(set(received)))
        self.assertEqual([e.id for e in timeline_page(self.session)[0]][:2], [inserted.id, expected[55]])

    def test_snapshot_cursor_is_immutable_when_its_parent_gets_new_reply(self):
        for i in range(36):
            self.add(-i)
        first, cursor = timeline_page(self.session)
        before = [e.id for e in timeline_page(self.session, cursor)[0]]
        self.add(5, parent=first[-1].id)
        self.assertEqual([e.id for e in timeline_page(self.session, cursor)[0]], before)

    def test_reply_deletion_between_pages_can_be_deduped_without_missing_records(self):
        oldest = self.add(-200)
        reply = self.add(0, parent=oldest.id)
        for i in range(65):
            self.add(-i-1)
        first, cursor = timeline_page(self.session)
        received = {e.id for e in first}
        reply.deleted_at = self.now
        self.session.add(reply)
        self.session.commit()
        while cursor:
            entries, cursor = timeline_page(self.session, cursor)
            received.update(e.id for e in entries)
        expected = set(self.session.exec(select(Message.id).where(Message.parent_message_id.is_(None))).all())
        self.assertEqual(received, expected)

    def test_empty_and_invalid_cursors(self):
        self.assertEqual(timeline_page(self.session), ([], None))
        for value in ['bad!', 'x'*513, 'W10', 'bnVsbA']:
            with self.subTest(value=value[:10]), self.assertRaises(ValueError):
                timeline_page(self.session, value)
