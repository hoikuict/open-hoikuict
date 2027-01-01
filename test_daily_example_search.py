"""Exercise optional search filters through real routes and a fictional SQLite corpus."""
from contextlib import closing
from html import unescape
import re
import sqlite3
import unittest
from urllib.parse import parse_qs, urlsplit

from sqlmodel import Session
from models import Classroom
import test_plan_docs as plan_fixtures


class DailyExampleSearchTests(unittest.TestCase):
    def setUp(self):
        self.fixture = plan_fixtures.PlanDocsIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.client = self.fixture.client
        self.client.cookies.update(self.fixture.staff_cookies())
        with Session(self.fixture.engine) as session:
            session.add(Classroom(name="りす組（1歳児）", display_order=3))
            session.commit()
        with closing(sqlite3.connect(self.fixture.corpus_path)) as db:
            db.row_factory = sqlite3.Row
            original = dict(db.execute("select * from daily_plan_examples where id='daily-001'").fetchone())
            for age, month in [(3, 9), (1, 8), (1, 9)]:
                record = dict(original, id=f"fiction-{age}-{month}", age_class=age, month=month,
                              source_ref=f"fiction:{age}:{month}", content_hash=f"fiction-{age}-{month}")
                db.execute(f"insert into daily_plan_examples ({','.join(record)}) values ({','.join('?' for _ in record)})", list(record.values()))
            db.commit()

    def search(self, **params):
        response = self.client.get("/plans/daily-plans/new", params={
            "target_date": "2026-09-01", "classroom_ref": "りす組（1歳児）", **params,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def test_each_combination_filters_real_corpus(self):
        for age, month, expected in [("3歳児", "8", 1), ("3歳児", "", 2), ("", "8", 2), ("", "", 4)]:
            with self.subTest(age=age, month=month):
                response = self.search(age_class=age, month=month)
                examples = response.context["examples"]
                self.assertEqual(len(examples), expected)
                self.assertEqual(response.context["selected_age_class"], age)
                self.assertEqual(response.context["selected_month"], int(month) if month else None)
                self.assertTrue(all(not age or e.age_class == age for e in examples))
                self.assertTrue(all(not month or e.month == int(month) for e in examples))
                self.assertTrue(all(not e.review_pending for e in examples))

    def test_empty_filters_do_not_reapply_calendar_defaults(self):
        default = self.search()
        self.assertEqual(default.context["selected_age_class"], "1歳児")
        self.assertEqual(default.context["selected_month"], 9)
        cleared = self.search(age_class="", month="")
        self.assertEqual(cleared.context["selected_age_class"], "")
        self.assertIsNone(cleared.context["selected_month"])
        self.assertEqual(cleared.context["form_values"]["age_class"], "1歳児")

    def test_keyword_only_search_spans_ages_and_months(self):
        result = self.search(age_class="", month="", q="粘土")
        self.assertEqual({e.age_class for e in result.context["examples"]}, {"1歳児", "3歳児"})
        self.assertEqual({e.month for e in result.context["examples"]}, {8, 9})
        self.assertEqual(self.search(age_class="", month="", q="架空の該当なし").context["examples"], [])

    def test_copy_link_keeps_filters_and_sets_only_draft_age(self):
        result = self.search(age_class="", month="", q="粘土")
        links = re.findall(r'class="button button--secondary daily-example-copy" href="([^"]+)"', result.text)
        selected_link = next(link for link in links if 'example_id=daily-001&' in unescape(link))
        copied = self.client.get(unescape(selected_link))
        query = parse_qs(urlsplit(unescape(selected_link)).query, keep_blank_values=True)
        self.assertEqual(query["age_class"], [""])
        self.assertEqual(query["month"], [""])
        self.assertEqual(query["q"], ["粘土"])
        self.assertEqual(copied.context["selected_age_class"], "")
        self.assertIsNone(copied.context["selected_month"])
        self.assertEqual(copied.context["form_values"]["age_class"], "3歳児")
        self.assertEqual(copied.context["form_values"]["target_date"], "2026-09-01")
        self.assertEqual(copied.context["form_values"]["classroom_ref"], "りす組（1歳児）")

    def test_validation_keeps_search_separate_from_draft(self):
        response = self.client.post("/plans/daily-plans", data={
            "age_class": "1歳児", "target_date": "", "classroom_ref": "りす組（1歳児）",
            "daily_aims": "編集中のねらい", "timeline_time": "10:00", "timeline_children": "架空の様子",
            "search_age_class": "", "search_month": "", "search_query": "粘土",
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["errors"])
        self.assertEqual(response.context["selected_age_class"], "")
        self.assertIsNone(response.context["selected_month"])
        self.assertEqual(response.context["search_query"], "粘土")
        self.assertEqual(response.context["form_values"]["age_class"], "1歳児")
        self.assertEqual(response.context["form_values"]["daily_aims"], "編集中のねらい")

    def test_calendar_return_keeps_original_day_and_class_after_search_or_invalid_save(self):
        calendar = self.client.get("/plans/daily-plans/", params={
            "year": 2026, "month": 8, "classroom_ref": "うさぎ組",
        })
        entry = next(a for a in re.findall(r'href="([^"]+)"', calendar.text)
                     if "target_date=2026-08-25" in a)
        params = parse_qs(urlsplit(unescape(entry)).query, keep_blank_values=True)
        self.assertEqual(params["calendar_date"], ["2026-08-25"])
        self.assertEqual(params["calendar_filter"], ["うさぎ組"])
        self.assertIn('id="daily-2026-08-25"', calendar.text)
        origin = {"calendar_date": "2026-08-25", "calendar_filter": "うさぎ組"}
        edited = dict(origin, target_date="2026-09-02", classroom_ref="ひよこ組")
        new = self.client.get(unescape(entry))
        searched = self.search(**edited, age_class="", month="8", q="粘土")
        copy_link = re.search(r'class="button button--secondary daily-example-copy" href="([^"]+)"', searched.text)
        copied = self.client.get(unescape(copy_link[1]))
        invalid = self.client.post("/plans/daily-plans", data=edited)
        self.assertTrue(invalid.context["field_errors"])
        for result in (new, searched, copied, invalid):
            back = urlsplit(result.context["daily_back_url"])
            self.assertEqual(back.path, "/plans/daily-plans/")
            self.assertEqual(back.fragment, "daily-2026-08-25")
            self.assertEqual(parse_qs(back.query), {
                "year": ["2026"], "month": ["8"], "classroom_ref": ["うさぎ組"],
            })
            self.assertIn('data-daily-back', result.text)
            self.assertEqual(result.text.count('name="calendar_date" value="2026-08-25"'), 2)

    def test_calendar_return_supports_all_classes_and_does_not_accept_urls(self):
        for room in ("", "//example.invalid/"):
            result = self.search(calendar_date="2026-08", calendar_filter=room)
            self.assertEqual(result.context["daily_back_url"], "/plans/daily-plans/?year=2026&month=8")
        for invalid in ("", "2026-02-30", "//example.invalid/", "2200-01"):
            result = self.search(calendar_date=invalid, calendar_filter="うさぎ組")
            self.assertEqual(result.context["daily_back_url"], "/plans/")

    def test_invalid_month_still_returns_validation_error(self):
        self.assertEqual(self.client.get("/plans/daily-plans/new?month=invalid").status_code, 422)

    def test_save_and_reopen_preserves_appended_text_and_rows(self):
        response = self.client.post("/plans/daily-plans", data={
            "target_date": "2026-11-11", "classroom_ref": "りす組（1歳児）", "age_class": "1歳児",
            "daily_aims": "色を探す。\r\n形を比べる。", "daily_content": "葉を拾う。\r\n並べてみる。",
            "timeline_row_key": ["row_1", "appended_1"], "timeline_time": ["9:30", "10:00"],
            "timeline_children": ["園庭を歩く。", "葉を並べる。"],
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        detail = self.client.get(response.headers["location"])
        self.assertEqual(detail.status_code, 200)
        document = detail.context["document"]
        sections = {section.section_key: section.body for section in document.sections}
        self.assertEqual(sections["daily_goal"], "色を探す。\n形を比べる。")
        self.assertEqual(sections["daily_content"], "葉を拾う。\n並べてみる。")
        self.assertEqual([row.start_time for row in document.schedule.rows], ["9:30", "10:00"])
        self.assertEqual([row.row_key for row in document.schedule.rows], ["row_1", "appended_1"])


if __name__ == "__main__":
    unittest.main()
