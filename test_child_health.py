import unittest
from datetime import date
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
from lxml import html
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from child_health_service import build_health_check_chart_records
from models import (
    Child,
    ChildAllergy,
    ChildHealthProfile,
    ChildProfileHistory,
    ChildStatus,
    Classroom,
    Family,
    HealthCheckCorrection,
    HealthCheckRecord,
    HealthCheckType,
)
import routers.child_health as child_health_module
import routers.children as children_module
from testing_helpers import authenticate_mock_staff


class ChildHealthRouterTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(self.engine)

        self.app = FastAPI()
        self.app.include_router(child_health_module.router)
        self.app.include_router(children_module.router)

        def override_get_session():
            with Session(self.engine) as session:
                yield session

        self.app.dependency_overrides[child_health_module.get_session] = override_get_session
        self.app.dependency_overrides[children_module.get_session] = override_get_session
        self.client = TestClient(self.app)
        authenticate_mock_staff(self.client, can_manage_child_records=True)

        with Session(self.engine) as session:
            classroom = Classroom(name="ひよこ組", display_order=1)
            family = Family(family_name="田中家")
            session.add(classroom)
            session.add(family)
            session.flush()

            child = Child(
                last_name="田中",
                first_name="さくら",
                last_name_kana="タナカ",
                first_name_kana="サクラ",
                birth_date=date(2021, 5, 5),
                enrollment_date=date(2024, 4, 1),
                status=ChildStatus.enrolled,
                classroom_id=classroom.id,
                family_id=family.id,
                extra_data={"allergy": ["卵"], "medical_notes": "エピペン携帯"},
            )
            session.add(child)
            session.commit()
            self.child_id = child.id

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def test_health_summary_bootstraps_legacy_health_data(self):
        response = self.client.get(f"/children/{self.child_id}/health")

        self.assertEqual(response.status_code, 200)
        self.assertIn("卵", response.text)
        self.assertIn("エピペン携帯", response.text)

        with Session(self.engine) as session:
            profile = session.exec(select(ChildHealthProfile).where(ChildHealthProfile.child_id == self.child_id)).first()
            allergies = session.exec(select(ChildAllergy).where(ChildAllergy.child_id == self.child_id)).all()

        self.assertIsNotNone(profile)
        self.assertEqual(profile.medical_history, "エピペン携帯")
        self.assertEqual(len(allergies), 1)
        self.assertEqual(allergies[0].allergen_name, "卵")

    def test_health_overview_lists_children_with_attention_flags(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertIn("健康管理一覧", response.text)
        self.assertIn("田中 さくら", response.text)
        self.assertIn("健診要確認", response.text)
        self.assertIn(f"/children/{self.child_id}/health", response.text)

    def test_reading_or_editing_other_child_fields_keeps_history_but_explicit_clear_works(self):
        with Session(self.engine) as session:
            child = session.get(Child, self.child_id)
            data = {
                "last_name": child.last_name, "first_name": child.first_name,
                "last_name_kana": child.last_name_kana, "first_name_kana": child.first_name_kana,
                "birth_date": str(child.birth_date), "enrollment_date": str(child.enrollment_date),
                "family_selection": str(child.family_id),
            }
            session.add(ChildHealthProfile(child_id=child.id, medical_history="健康側の記録", updated_by="記録担当"))
            session.commit()
        profile_url = f"/children/{self.child_id}/health/profile"
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get(profile_url).context["profile"].medical_history, "健康側の記録")
        for fields, expected, actor in [
            ({}, "健康側の記録", "記録担当"),
            ({"medical_notes": "エピペン携帯"}, "健康側の記録", "記録担当"),
            ({"medical_notes": "訂正"}, "訂正", "テスト職員"),
            ({"medical_notes": ""}, None, "テスト職員"),
        ]:
            saved = self.client.post(
                f"/children/{self.child_id}/edit", data={**data, **fields}, follow_redirects=False,
            )
            self.assertEqual(saved.status_code, 303)
            profile = self.client.get(profile_url).context["profile"]
            self.assertEqual((profile.medical_history, profile.updated_by), (expected, actor))
        with Session(self.engine) as session:
            child = session.get(Child, self.child_id)
            self.assertEqual(child.extra_data, {"medical_notes": "", "allergy": ["卵"]})

    def test_can_add_health_check_record_and_render_chart(self):
        response = self.client.post(
            f"/children/{self.child_id}/health/check-records",
            data={
                "check_type": "periodic",
                "checked_at": "2026-04-01",
                "height_cm": "98.4",
                "weight_kg": "14.8",
                "temperature": "36.7",
                "general_condition": "元気",
                "overall_result": "良好",
                "doctor_name": "園医",
                "range_key": "all",
            },
            follow_redirects=False,
        )

        self.assertEqual(response.status_code, 303)
        self.assertIn("notice=created", response.headers["location"])

        page = self.client.get(f"/children/{self.child_id}/health/check-records?range=all")
        self.assertEqual(page.status_code, 200)
        self.assertIn("height-chart", page.text)
        self.assertIn("2026-04-01", page.text)
        self.assertIn("98.4", page.text)
        self.assertIn("14.8", page.text)

        with Session(self.engine) as session:
            record = session.exec(select(HealthCheckRecord).where(HealthCheckRecord.child_id == self.child_id)).first()

        self.assertIsNotNone(record)
        self.assertEqual(record.doctor_name, "園医")

    def test_missing_measurement_date_keeps_the_add_form_without_writing(self):
        url = f"/children/{self.child_id}/health/check-records"
        data = dict(height_cm="75.9", weight_kg="9.8", general_condition="見本のメモ",
                    requires_followup="on", followup_notes="次回も確認", range_key="all")
        for fields in ({}, {"checked_at": ""}, {"checked_at": "   "}):
            with self.subTest(fields=fields):
                response = self.client.post(url, data={**data, **fields})
                self.assertEqual(response.status_code, 400)
                page = html.fromstring(response.text)
                field = page.get_element_by_id("checked-at")
                self.assertIn("required", field.attrib)
                self.assertIn("autofocus", field.attrib)
                self.assertEqual(field.get("aria-invalid"), "true")
                self.assertFalse(field.get("value").strip())
                self.assertEqual(page.get_element_by_id(field.get("aria-describedby")).text,
                                 "測定日を入力してください。")
                form = field.xpath("ancestor::form")[0]
                self.assertEqual(form.fields["height_cm"], "75.9")
                self.assertEqual(form.fields["weight_kg"], "9.8")
                self.assertEqual(form.fields["general_condition"], "見本のメモ")
                self.assertEqual(form.fields["range_key"], "all")
                self.assertTrue(form.inputs["requires_followup"].checked)
                self.assertEqual(form.fields["followup_notes"], "次回も確認")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(HealthCheckRecord)).all(), [])
        saved = self.client.post(url, data={**data, "checked_at": "2026-04-01"}, follow_redirects=False)
        self.assertEqual(saved.status_code, 303)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(HealthCheckRecord)).one().height_cm, 75.9)

    def test_correction_date_error_and_cancel_keep_record_and_range(self):
        url = f"/children/{self.child_id}/health/check-records"
        self.client.post(url, data={"checked_at": "2026-04-01", "height_cm": "95"})
        page = html.fromstring(self.client.get(url + "?range=all").text)
        edit = page.xpath('//a[text()="訂正"]')[0]
        self.assertEqual(urlsplit(edit.get("href")).fragment, "correction-reason")
        editing = html.fromstring(self.client.get(edit.get("href")).text)
        form = editing.xpath('//form[.//input[@id="correction-reason"]]')[0]
        data = dict(form.form_values())
        missing = self.client.post(form.action, data={**data, "checked_at": "", "correction_reason": ""})
        self.assertEqual(missing.status_code, 400)
        self.assertIn("測定日を入力してください。", missing.text)
        self.assertIn('name="correction_reason"', missing.text)
        data.update(checked_at="", height_cm="96", correction_reason="転記の訂正")
        response = self.client.post(form.action, data=data)
        self.assertEqual(response.status_code, 400)
        error = html.fromstring(response.text)
        retry = error.xpath('//form[.//input[@name="record_id"]]')[0]
        for name in ("record_id", "revision", "range_key", "height_cm", "correction_reason"):
            self.assertEqual(retry.fields[name], data[name])
        cancel = error.xpath('//a[text()="訂正をやめる"]/@href')[0]
        self.assertEqual(urlsplit(cancel).fragment, edit.get("id"))
        cancelled = self.client.get(cancel)
        self.assertEqual(cancelled.context["selected_range"], "all")
        self.assertIsNone(cancelled.context["editing_record"])
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(HealthCheckRecord)).one().height_cm, 95)
            self.assertEqual(session.exec(select(HealthCheckCorrection)).all(), [])
        data["checked_at"] = "2026-04-01"
        saved = self.client.post(retry.action, data=data, follow_redirects=False)
        self.assertEqual(saved.status_code, 303)
        self.assertEqual(urlsplit(saved.headers["location"]).fragment, edit.get("id"))
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(HealthCheckRecord)).one().height_cm, 96)
            self.assertEqual(session.exec(select(HealthCheckCorrection)).one().reason, "転記の訂正")

    def test_health_overview_filters_survive_range_change_error_and_save(self):
        filters = dict(status="all", attention="needs_attention", classroom_id="1", q="田中 さくら")
        overview = html.fromstring(self.client.get("/health", params=filters).text)
        link = overview.xpath('//a[text()="健診記録"]/@href')[0]
        page = html.fromstring(self.client.get(link + "&return_to=ignored").text)
        all_dates = page.xpath('//a[text()="在籍期間すべて"]/@href')[0]
        form = html.fromstring(self.client.get(all_dates).text).xpath('//form[.//input[@name="checked_at"]]')[0]
        self.assertEqual(form.fields["range_key"], "all")
        invalid = self.client.post(form.action, data={"checked_at": "", "range_key": "all"})
        saved = self.client.post(form.action, data={"checked_at": "2026-04-01", "range_key": "all"})
        self.assertEqual(saved.status_code, 200)
        for response in (invalid, saved):
            back = html.fromstring(response.text).xpath('//a[text()="健康一覧へ"]/@href')[0]
            target = urlsplit(back)
            self.assertEqual(target.path, "/health")
            self.assertEqual(parse_qs(target.query), {k: [v] for k, v in filters.items()})
            self.assertEqual(target.fragment, f"health-child-{self.child_id}")
            self.assertIsNotNone(overview.get_element_by_id(target.fragment))

    def test_chart_records_keep_same_day_different_check_types(self):
        records = [
            HealthCheckRecord(
                child_id=self.child_id,
                check_type=HealthCheckType.entrance,
                checked_at=date(2026, 4, 1),
                height_cm=97.1,
            ),
            HealthCheckRecord(
                child_id=self.child_id,
                check_type=HealthCheckType.periodic,
                checked_at=date(2026, 4, 1),
                height_cm=98.4,
            ),
        ]

        chart_records = build_health_check_chart_records(records, range_key="all")

        self.assertEqual(len(chart_records), 2)
        self.assertEqual({record.check_type for record in chart_records}, {HealthCheckType.entrance, HealthCheckType.periodic})

    def test_view_only_cannot_post_health_profile(self):
        response = self.client.post(
            f"/children/{self.child_id}/health/profile?as=view_only",
            data={"medical_history": "更新"},
            follow_redirects=False,
        )

        self.assertEqual(response.status_code, 403)

    def test_view_only_allergy_list_rejects_all_writes_even_with_current_version(self):
        path = f"/children/{self.child_id}/health/allergies"
        record = self.client.post(path, data={"allergen_name": "小麦", "removal_required": "yes"})
        item_id = record.url.params["saved"]
        version = self._allergy_version(self.client.get(f"{path}?edit={item_id}"))
        page = html.fromstring(self.client.get(path + "?as=view_only").text)
        self.assertFalse(page.xpath('//form[@id="allergy-form"]//button[@type="submit"]'))
        self.assertFalse(page.xpath('//a[text()="編集する"]'))
        for action in ("", f"/{item_id}/deactivate", f"/{item_id}/reactivate"):
            response = self.client.post(f"{path}{action}?as=view_only", data={
                "allergy_id": item_id, "allergy_version": version,
                "allergen_name": "小麦", "removal_required": "no",
            })
            self.assertEqual(response.status_code, 403)
        with Session(self.engine) as session:
            current = session.get(ChildAllergy, int(item_id))
            self.assertTrue(current.is_active)
            self.assertTrue(current.removal_required)
            self.assertEqual(current.updated_at.isoformat(), version)

    def test_health_profile_uses_nursery_priority_management_items(self):
        page = self.client.get(f"/children/{self.child_id}/health/profile")

        self.assertEqual(page.status_code, 200)
        for label in (
            "アレルギーあり",
            "エピペンあり",
            "アナフィラキシーあり",
            "熱性けいれんあり",
            "肘内障あり",
            "与薬あり",
            "その他の管理事項",
        ):
            self.assertIn(label, page.text)
        self.assertNotIn("医療的ケアが必要", page.text)
        self.assertNotIn("SIDS高リスク対象", page.text)

    def test_can_save_priority_management_items(self):
        response = self.client.post(
            f"/children/{self.child_id}/health/profile",
            data={
                "has_allergy": "on",
                "has_epipen": "on",
                "has_anaphylaxis": "on",
                "has_febrile_seizure": "on",
                "has_nursemaids_elbow": "on",
                "has_medication": "on",
                "other_management_items": "食後の運動に注意",
            },
            follow_redirects=False,
        )

        self.assertEqual(response.status_code, 303)
        with Session(self.engine) as session:
            profile = session.exec(
                select(ChildHealthProfile).where(ChildHealthProfile.child_id == self.child_id)
            ).first()

        self.assertTrue(profile.has_allergy)
        self.assertTrue(profile.has_epipen)
        self.assertTrue(profile.has_anaphylaxis)
        self.assertTrue(profile.has_febrile_seizure)
        self.assertTrue(profile.has_nursemaids_elbow)
        self.assertTrue(profile.has_medication)
        self.assertEqual(profile.other_management_items, "食後の運動に注意")
        with Session(self.engine) as session:
            child = session.get(Child, self.child_id)
            self.assertEqual(child.extra_data["allergy"], ["卵"])
            self.assertEqual(session.exec(select(ChildAllergy.allergen_name)).all(), ["卵"])

    def _assert_removal_choice(self, response, selected=None):
        choices = html.fromstring(response.text).xpath('//input[@name="removal_required"]')
        self.assertCountEqual([item.get("value") for item in choices], ["yes", "no"])
        self.assertTrue(all(item.get("type") == "radio" for item in choices))
        self.assertTrue(any("required" in item.attrib for item in choices))
        checked = [item.get("value") for item in choices if "checked" in item.attrib]
        self.assertEqual(checked, [selected] if selected else [])

    def test_new_allergy_needs_a_name_and_an_explicit_removal_choice(self):
        with Session(self.engine) as session:
            session.get(Child, self.child_id).extra_data = {}
            session.commit()

        path = f"/children/{self.child_id}/health/allergies"
        self._assert_removal_choice(self.client.get(path))
        for choice in ({}, {"removal_required": "unknown"}, {"removal_required": ["yes", "no"]}):
            response = self.client.post(path, data={"allergen_name": "小麦", **choice})
            self.assertEqual(response.status_code, 400)
            self.assertIn('value="小麦"', response.text)
            self._assert_removal_choice(response)

        response = self.client.post(path, data={"allergen_name": " ", "removal_required": "no"})
        self.assertEqual(response.status_code, 400)
        self._assert_removal_choice(response, "no")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(ChildAllergy)).all(), [])

    def test_allergy_removal_choice_is_saved_per_record_and_reset_for_the_next_entry(self):
        path = f"/children/{self.child_id}/health/allergies"
        data = {"allergen_name": "小麦", "removal_required": "no"}
        created = self.client.post(path, data=data)
        self.assertEqual(created.status_code, 200)
        self.assertIn("小麦を追加しました。除去対応は「不要」です。", created.text)
        self.assertNotIn("小麦", str(created.url))
        self._assert_removal_choice(created)
        with Session(self.engine) as session:
            record = session.exec(select(ChildAllergy).where(ChildAllergy.allergen_name == "小麦")).one()
            self.assertFalse(record.removal_required)

        edit = f"{path}?edit={record.id}"
        edit_page = self.client.get(edit)
        self._assert_removal_choice(edit_page, "no")
        data["allergy_version"] = self._allergy_version(edit_page)
        for choice in ({}, {"removal_required": "unknown"}):
            response = self.client.post(path, data={
                "allergy_id": record.id, "allergen_name": "牛乳",
                "allergy_version": data["allergy_version"], **choice,
            })
            self.assertEqual(response.status_code, 400)
            self.assertIn("アレルギーを編集", response.text)
            self._assert_removal_choice(response)
        with Session(self.engine) as session:
            unchanged = session.get(ChildAllergy, record.id)
            self.assertEqual(unchanged.allergen_name, "小麦")
            self.assertFalse(unchanged.removal_required)

        updated = self.client.post(path, data={**data, "allergy_id": record.id, "removal_required": "yes"})
        self.assertEqual(updated.status_code, 200)
        self.assertIn("小麦を更新しました。除去対応は「必要」です。", updated.text)
        self._assert_removal_choice(updated)
        self._assert_removal_choice(self.client.get(edit), "yes")

    def _allergy_version(self, response):
        return html.fromstring(response.text).xpath(
            '//form[@id="allergy-form"]//input[@name="allergy_version"]/@value'
        )[0]

    def test_allergy_conflict_keeps_current_choice_and_unsaved_input(self):
        path = f"/children/{self.child_id}/health/allergies"
        data = {"allergen_name": "小麦", "removal_required": "no"}
        added = self.client.post(path, data=data)
        allergy_id = int(added.url.params["saved"])
        edit = f"{path}?edit={allergy_id}"
        old = self._allergy_version(self.client.get(edit))
        data.update(allergy_id=allergy_id, allergy_version=old)
        self.assertEqual(self.client.post(path, data={**data, "removal_required": "yes"}).status_code, 200)
        for version in (old, ""):
            response = self.client.post(path, data={**data, "notes": "備考の追加", "allergy_version": version})
            self.assertEqual(response.status_code, 409)
            self.assertIn("保存しませんでした", response.text)
            self.assertIn("備考の追加", response.text)
            self.assertIn("最新の登録は有効・除去対応「必要」", response.text)
            self.assertIn("最新の登録内容で開き直す", response.text)
            self.assertTrue(html.fromstring(response.text).xpath(
                '//form[@id="allergy-form"]//button[@type="submit" and @disabled]'
            ))
            result = self.client.post(f"{path}/{allergy_id}/deactivate", data={"allergy_version": version})
            self.assertEqual(result.status_code, 409)
        with Session(self.engine) as session:
            record = session.get(ChildAllergy, allergy_id)
            self.assertTrue(record.removal_required)
            self.assertTrue(record.is_active)
            self.assertIsNone(record.notes)
        data["allergy_version"] = self._allergy_version(self.client.get(edit))
        denied = self.client.post(path, data={**data, "allergen_name": " "})
        self.assertEqual(denied.status_code, 400)
        self.assertEqual(self._allergy_version(denied), data["allergy_version"])

    def test_inactive_allergy_stays_inactive_and_preserves_overview_query(self):
        path = f"/children/{self.child_id}/health"
        query = "status=all&attention=all&classroom_id=&q=田中"
        page = html.fromstring(self.client.get("/health?" + query).text)
        summary = page.get_element_by_id(f"health-summary-{self.child_id}").get("href")
        self.assertEqual(parse_qs(urlsplit(summary).query), parse_qs(query))
        document = html.fromstring(self.client.get(summary).text)
        allergies = document.xpath('//a[text()="アレルギー管理"]/@href')[0]
        self.assertEqual(parse_qs(urlsplit(allergies).query), parse_qs(query))
        data = {"allergen_name": "小麦", "removal_required": "no"}
        added = self.client.post(allergies, data=data)
        allergy_id = int(added.url.params["saved"])
        edit = f"{path}/allergies?edit={allergy_id}&{query}"
        version = self._allergy_version(self.client.get(edit))
        response = self.client.post(
            f"{path}/allergies/{allergy_id}/deactivate?{query}",
            data={"allergy_version": version}, follow_redirects=False,
        )
        self.assertTrue(response.headers["location"].endswith(f"#allergy-{allergy_id}"))
        edit_page = self.client.get(edit)
        self.assertIn("解除済みの品目です", edit_page.text)
        doc = html.fromstring(edit_page.text)
        cancel = doc.xpath('//a[text()="キャンセル"]/@href')[0]
        self.assertEqual(urlsplit(cancel).fragment, f"allergy-{allergy_id}")
        self.assertEqual(parse_qs(urlsplit(cancel).query), parse_qs(query))
        form_action = doc.get_element_by_id("allergy-form").get("action")
        result = self.client.post(form_action, data={
            "allergy_id": allergy_id, "allergen_name": "小麦", "removal_required": "yes",
            "allergy_version": self._allergy_version(edit_page),
        })
        self.assertIn("小麦を更新しました。解除済みのままです", result.text)
        back = html.fromstring(result.text).xpath('//a[text()="健康一覧へ"]/@href')[0]
        self.assertEqual(parse_qs(urlsplit(back).query), parse_qs(query))
        self.assertEqual(urlsplit(back).fragment, f"health-summary-{self.child_id}")
        with Session(self.engine) as session:
            self.assertFalse(session.get(ChildAllergy, allergy_id).is_active)

    def test_health_cross_links_keep_only_overview_filters(self):
        filters = dict(status="all", attention="needs_attention", classroom_id="1", q="田中 さくら")
        path = f"/children/{self.child_id}/health"
        for source, label, destination in (
            ("", "健診記録とグラフ", "/check-records"),
            ("/check-records", "健康サマリーへ", ""),
            ("/check-records", "アレルギー管理へ", "/allergies"),
            ("/allergies", "健診記録へ", "/check-records"),
            ("/allergies", "健康サマリーへ", ""),
        ):
            with self.subTest(source=source, label=label):
                response = self.client.get(path + source, params={
                    **filters, "return_to": "ignored", "notice": "ignored", "range": "all",
                })
                page = html.fromstring(response.text)
                href = page.xpath('//a[text()=$title]/@href', title=label)[0]
                self.assertEqual(urlsplit(href).path, path + destination)
                self.assertEqual(parse_qs(urlsplit(href).query), {k: [v] for k, v in filters.items()})
                self.assertEqual(self.client.get(href).status_code, 200)

    def test_can_edit_existing_allergy(self):
        with Session(self.engine) as session:
            session.add(
                ChildAllergy(
                    child_id=self.child_id,
                    allergen_name="牛乳",
                    severity="mild",
                    is_active=True,
                )
            )
            session.commit()
            allergy = session.exec(
                select(ChildAllergy)
                .where(ChildAllergy.child_id == self.child_id, ChildAllergy.allergen_name == "牛乳")
            ).first()

        edit_page = self.client.get(f"/children/{self.child_id}/health/allergies?edit={allergy.id}")
        self.assertEqual(edit_page.status_code, 200)
        self.assertIn("アレルギーを編集", edit_page.text)
        self.assertIn('value="牛乳"', edit_page.text)

        update_response = self.client.post(
            f"/children/{self.child_id}/health/allergies",
            data={
                "allergy_id": str(allergy.id),
                "allergy_version": self._allergy_version(edit_page),
                "allergen_category": "other_food",
                "allergen_name": "牛乳",
                "severity": "severe",
                "symptoms": "発疹",
                "diagnosis_confirmed": "on",
                "removal_required": "no",
                "action_plan": "救急対応",
            },
            follow_redirects=False,
        )
        self.assertEqual(update_response.status_code, 303)
        self.assertIn("notice=updated", update_response.headers["location"])

        with Session(self.engine) as session:
            updated = session.get(ChildAllergy, allergy.id)
            history = session.exec(
                select(ChildProfileHistory)
                .where(ChildProfileHistory.child_id == self.child_id)
                .order_by(ChildProfileHistory.recorded_at.desc(), ChildProfileHistory.id.desc())
            ).first()

        self.assertEqual(updated.severity.value, "severe")
        self.assertEqual(updated.symptoms, "発疹")
        self.assertEqual(updated.action_plan, "救急対応")
        self.assertEqual(history.snapshot["_history_source"], "health_management")
        allergy_change = history.snapshot["_allergy_changes"][0]
        self.assertEqual(allergy_change["title"], "牛乳を更新")
        changed_keys = {field["key"] for field in allergy_change["fields"]}
        self.assertIn("severity", changed_keys)
        self.assertIn("symptoms", changed_keys)
        self.assertIn("action_plan", changed_keys)
        self.assertIn("removal_required", changed_keys)
        self.assertFalse(updated.removal_required)

        history_page = self.client.get(f"/children/{self.child_id}/history")
        self.assertEqual(history_page.status_code, 200)
        self.assertIn("健康管理", history_page.text)
        self.assertIn("更新: テスト職員", history_page.text)
        self.assertIn("牛乳を更新", history_page.text)

        detail_page = self.client.get(f"/children/{self.child_id}/history/{history.id}")
        self.assertEqual(detail_page.status_code, 200)
        self.assertIn("アレルギー詳細", detail_page.text)
        self.assertIn("変更前: 軽度", detail_page.text)
        self.assertIn("重度", detail_page.text)

    def test_direct_allergy_registration_does_not_also_import_the_same_name(self):
        with Session(self.engine) as session:
            child = session.get(Child, self.child_id)
            child.extra_data = {"allergy": ["卵", "牛乳"]}
            session.add(ChildHealthProfile(child_id=child.id))
            session.commit()

        path = f"/children/{self.child_id}/health/allergies"
        for severity, expected in [("severe", ["severe"]), ("moderate", ["severe", "moderate"])]:
            response = self.client.post(path, data={
                "allergen_category": "other_food", "allergen_name": " 卵 ", "severity": severity,
                "removal_required": "no",
            }, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            with Session(self.engine) as session:
                eggs = session.exec(select(ChildAllergy).where(ChildAllergy.allergen_name == "卵")
                                    .order_by(ChildAllergy.id)).all()
                self.assertEqual([row.severity.value for row in eggs], expected)
                child = session.get(Child, self.child_id)
                self.assertCountEqual(child.extra_data["allergy"], ["牛乳"] + ["卵"] * len(expected))

    def test_unrelated_saves_preserve_separate_history_and_unmigrated_allergies(self):
        with Session(self.engine) as session:
            session.add(ChildHealthProfile(child_id=self.child_id, medical_history="園内の\n既往歴"))
            session.commit()
        url = f"/children/{self.child_id}/health"
        saved = self.client.post(
            url + "/allergies",
            data={"allergen_category": "other_food", "allergen_name": "牛乳",
                  "severity": "moderate", "removal_required": "no"},
            follow_redirects=False,
        )
        self.assertEqual(saved.status_code, 303)
        for fields in [{}, {"medical_history": "園内の\r\n既往歴"}]:
            response = self.client.post(
                url + "/profile", data={"has_epipen": "on", **fields}, follow_redirects=False,
            )
            self.assertEqual(response.status_code, 303)
            with Session(self.engine) as session:
                profile = session.exec(select(ChildHealthProfile)).one()
                self.assertEqual(profile.medical_history, "園内の\n既往歴")
                child = session.get(Child, self.child_id)
                self.assertEqual(child.extra_data["medical_notes"], "エピペン携帯")
                self.assertCountEqual(child.extra_data["allergy"], ["卵", "牛乳"])
        for change in ["訂正後", ""]:
            response = self.client.post(url + "/profile", data={"medical_history": change}, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            with Session(self.engine) as session:
                self.assertEqual(session.get(Child, self.child_id).extra_data["medical_notes"], change)

    def test_allergy_deactivate_updates_legacy_extra_data(self):
        create_response = self.client.post(
            f"/children/{self.child_id}/health/allergies",
            data={
                "allergen_category": "other_food",
                "allergen_name": "牛乳",
                "severity": "moderate",
                "diagnosis_confirmed": "on",
                "removal_required": "on",  # 旧フォームのチェックあり
            },
            follow_redirects=False,
        )
        self.assertEqual(create_response.status_code, 303)

        with Session(self.engine) as session:
            child = session.get(Child, self.child_id)
            allergy = session.exec(
                select(ChildAllergy)
                .where(ChildAllergy.child_id == self.child_id, ChildAllergy.allergen_name == "牛乳")
            ).first()

        self.assertIn("牛乳", child.extra_data["allergy"])
        self.assertIn("卵", child.extra_data["allergy"])
        self.assertEqual(child.extra_data["medical_notes"], "エピペン携帯")
        self.assertIsNotNone(allergy)
        self.assertTrue(allergy.removal_required)

        deactivate_response = self.client.post(
            f"/children/{self.child_id}/health/allergies/{allergy.id}/deactivate",
            data={"allergy_version": allergy.updated_at.isoformat()},
            follow_redirects=False,
        )
        self.assertEqual(deactivate_response.status_code, 303)
        self.assertIn("notice=deactivated", deactivate_response.headers["location"])

        with Session(self.engine) as session:
            child = session.get(Child, self.child_id)
            updated = session.get(ChildAllergy, allergy.id)
            history = session.exec(
                select(ChildProfileHistory)
                .where(ChildProfileHistory.child_id == self.child_id)
                .order_by(ChildProfileHistory.recorded_at.desc(), ChildProfileHistory.id.desc())
            ).first()

        self.assertFalse(updated.is_active)
        self.assertNotIn("牛乳", child.extra_data["allergy"])
        self.assertEqual(history.snapshot["_allergy_changes"][0]["title"], "牛乳を解除")

        profile_url = f"/children/{self.child_id}/health/profile"
        clear = self.client.post(profile_url, data={"medical_history": "訂正"}, follow_redirects=False)
        self.assertEqual(clear.status_code, 303)
        self.assertFalse(self.client.get(profile_url).context["profile"].has_allergy)

        reactivate_response = self.client.post(
            f"/children/{self.child_id}/health/allergies/{allergy.id}/reactivate",
            data={"allergy_version": updated.updated_at.isoformat()},
            follow_redirects=False,
        )
        self.assertEqual(reactivate_response.status_code, 303)
        self.assertIn("notice=reactivated", reactivate_response.headers["location"])
        self.assertIn("アレルギー情報を再有効化しました。", self.client.get(reactivate_response.headers["location"]).text)
        self.assertNotIn("アレルギー情報を解除しました。", self.client.get(deactivate_response.headers["location"]).text)
        self.assertTrue(self.client.get(profile_url).context["profile"].has_allergy)

        with Session(self.engine) as session:
            child = session.get(Child, self.child_id)
            histories = session.exec(
                select(ChildProfileHistory)
                .where(ChildProfileHistory.child_id == self.child_id)
                .order_by(ChildProfileHistory.recorded_at, ChildProfileHistory.id)
            ).all()

        allergy_event_titles = [
            change["title"]
            for item in histories
            for change in (item.snapshot or {}).get("_allergy_changes", [])
        ]
        self.assertIn("牛乳を追加", allergy_event_titles)
        self.assertIn("牛乳を解除", allergy_event_titles)
        self.assertIn("牛乳を再有効化", allergy_event_titles)
        self.assertIn("牛乳", child.extra_data["allergy"])


if __name__ == "__main__":
    unittest.main()
