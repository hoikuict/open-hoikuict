import json
import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import growth_reference as growth


class GrowthReferenceTests(unittest.TestCase):
    def setUp(self):
        growth.load_reference.cache_clear()
        self.data = growth.load_reference()

    def tearDown(self):
        growth.load_reference.cache_clear()

    def bounds(self, sex, metric, age):
        return growth.reference_range(self.data['series'][sex][metric], age)

    def test_published_reference_points_and_units(self):
        # Independent anchor values read from tables 8-1..4 and official summary 1..2.
        anchors = [
            ('male', 'weight_kg', 0, [2.32, 3.82]),
            ('female', 'weight_kg', 0, [2.22, 3.66]),
            ('male', 'weight_kg', 1.5, [3.76, 5.80]),
            ('female', 'weight_kg', 15, [7.49, 10.97]),
            ('male', 'weight_kg', 75, [16.28, 26.04]),
            ('female', 'weight_kg', 75, [15.52, 27.01]),
            ('male', 'height_cm', 0, [45.2, 52.7]),
            ('female', 'height_cm', 0, [44.5, 52.0]),
            ('male', 'height_cm', 15, [71.6, 81.1]),
            ('female', 'height_cm', 15, [70.3, 80.0]),
            ('male', 'height_cm', 75, [106.3, 123.2]),
            ('female', 'height_cm', 75, [105.4, 123.2]),
        ]
        for sex, metric, age, expected in anchors:
            with self.subTest(sex=sex, metric=metric, age=age):
                self.assertEqual(self.bounds(sex, metric, age), expected)

    def test_neonatal_weight_loss_is_preserved(self):
        self.assertEqual(self.bounds('male', 'weight_kg', 2/growth.MONTH_DAYS), [2.21, 3.65])
        self.assertEqual(self.bounds('female', 'weight_kg', 4/growth.MONTH_DAYS), [2.13, 3.51])

    def test_height_posture_step_is_not_smoothed(self):
        self.assertEqual(self.bounds('male', 'height_cm', 24), [78.3, 89.3])
        before = self.bounds('male', 'height_cm', 24-1e-7)
        self.assertAlmostEqual(before[0], 79.1, places=3)
        self.assertAlmostEqual(before[1], 90.1, places=3)
        after = self.bounds('male', 'height_cm', 24+1e-7)
        self.assertAlmostEqual(after[0], 78.3, places=3)
        self.assertIsNotNone(self.bounds('male', 'height_cm', 22.5))
        self.assertIsNotNone(self.bounds('female', 'height_cm', 25.5))

    def test_no_invented_height_values_or_extrapolation(self):
        for sex in ('male', 'female'):
            for age in (-1, 0.25, 0.5, 0.74, 75.001):
                self.assertIsNone(self.bounds(sex, 'height_cm', age))
            for age in (-1, 75.001):
                self.assertIsNone(self.bounds(sex, 'weight_kg', age))
            self.assertIsNotNone(self.bounds(sex, 'height_cm', .75))

    def test_interpolation_of_published_centiles(self):
        self.assertEqual(self.bounds('male', 'height_cm', 15.5), [72.05, 81.65])
        self.assertEqual(self.bounds('female', 'weight_kg', 74.5), [15.455, 26.78])

    def test_reference_age_uses_report_time_scale_including_leap_day(self):
        self.assertEqual(growth.age_months(date(2024,2,29), date(2024,3,30)), 30*12/365.25)
        payload = growth.build_growth_reference([date(2025,2,28)], birth_date=date(2024,2,29), sex='male')
        self.assertEqual(payload['measurements'][0]['age_label'], '1歳0か月')

    def test_single_record_and_range_boundary_do_not_expand_to_full_childhood(self):
        birth = date(2025,1,1)
        payload = growth.build_growth_reference([date(2026,1,1)], birth_date=birth, sex='female')
        self.assertEqual(payload['status'], 'available')
        points = payload['curves']['height_cm'][0]
        day = (date(2026,1,1)-date(1970,1,1)).days*growth.DAY_MS
        self.assertAlmostEqual(points[0]['x'], day-30*growth.DAY_MS, delta=1)
        self.assertAlmostEqual(points[-1]['x'], day+30*growth.DAY_MS, delta=1)

    def test_rendered_segments_keep_separate_edges_at_two_years(self):
        birth = date(2024,1,1)
        payload = growth.build_growth_reference([birth+timedelta(days=700), birth+timedelta(days=760)], birth_date=birth, sex='male')
        first, second = payload['curves']['height_cm']
        self.assertEqual(first[-1]['x'], second[0]['x'])
        self.assertAlmostEqual(first[-1]['lower']-second[0]['lower'], .8)
        self.assertEqual(len(payload['curves']['weight_kg']), 1)

    def test_missing_profile_data_and_reference_file_are_nonfatal(self):
        for birth, sex, expected in [(None,'male','missing_birth_date'),(date(2025,1,1),'not_set','missing_sex')]:
            payload = growth.build_growth_reference([date(2026,1,1)], birth_date=birth, sex=sex)
            self.assertEqual(payload['status'], expected)
            self.assertEqual(payload['curves']['height_cm'], [])
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(growth, 'DATA_PATH', Path(folder)/'missing.json'):
                growth.load_reference.cache_clear()
                self.assertEqual(growth.build_growth_reference([date(2026,1,1)], birth_date=date(2025,1,1), sex='male')['status'], 'unavailable')

    def test_bad_reference_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'bad.json'
            data = json.loads(growth.DATA_PATH.read_text(encoding='utf-8'))
            data['series']['male']['height_cm'][0][0][1] = 999
            path.write_text(json.dumps(data), encoding='utf-8')
            with patch.object(growth, 'DATA_PATH', path):
                growth.load_reference.cache_clear()
                self.assertIsNone(growth.load_reference())

    def test_empty_outside_and_partial_ranges(self):
        self.assertEqual(growth.build_growth_reference([],birth_date=date(2025,1,1),sex='male')['status'],'empty')
        self.assertEqual(growth.build_growth_reference([date(2025,1,1)],birth_date=date(2026,1,1),sex='male')['status'],'out_of_range')
        self.assertEqual(growth.build_growth_reference([date(2025,1,3)],birth_date=date(2025,1,1),sex='male')['status'],'partial')


class GrowthPayloadTests(unittest.TestCase):
    def test_measurements_and_same_day_records_are_preserved(self):
        from child_health_service import build_measurement_chart_payload
        from models import ChildSex, HealthCheckRecord, HealthCheckType
        records = [HealthCheckRecord(child_id=1,checked_at=date(2026,4,1),check_type=kind,height_cm=h,weight_kg=w)
                   for kind,h,w in [(HealthCheckType.entrance,70,None),(HealthCheckType.periodic,None,8.5)]]
        child=SimpleNamespace(birth_date=date(2025,5,15),sex=ChildSex.male)
        payload=build_measurement_chart_payload(records,child=child)
        self.assertEqual(payload['labels'],['2026-04-01']*2)
        self.assertEqual(payload['height_values'],[70,None])
        self.assertEqual(payload['weight_values'],[None,8.5])
        self.assertEqual(payload['growth_reference']['sex_label'],'男子')
        self.assertEqual(len(payload['growth_reference']['measurements']),2)


class GrowthRouteTests(unittest.TestCase):
    def setUp(self):
        from test_child_health import ChildHealthRouterTests
        self.fixture = ChildHealthRouterTests()
        self.fixture.setUp()

    def tearDown(self):
        self.fixture.tearDown()

    def payload(self, response):
        self.assertIn('js/health-growth.js?v=',response.text)
        self.assertIn('css/health-growth.css?v=',response.text)
        return json.loads(re.search(r'<script id="measurement-chart-data"[^>]*>(.*?)</script>', response.text, re.S).group(1))

    def test_staff_page_uses_child_profile_and_post_validation_keeps_reference(self):
        from sqlmodel import Session
        from models import Child, ChildSex
        with Session(self.fixture.engine) as db:
            child=db.get(Child,self.fixture.child_id)
            child.birth_date=date(2025,5,15);child.sex=ChildSex.female
            db.add(child);db.commit()
        route=f'/children/{self.fixture.child_id}/health/check-records'
        self.fixture.client.post(route,data={'checked_at':'2026-04-01','height_cm':'70','range_key':'all'})
        response=self.fixture.client.get(route+'?range=all')
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.payload(response)['growth_reference']['sex_label'],'女子')
        error=self.fixture.client.post(route,data={'checked_at':'2026-02-30','height_cm':'71','range_key':'all'})
        self.assertEqual(error.status_code,400)
        self.assertEqual(self.payload(error)['growth_reference']['status'],'available')
        self.assertIn('value="71"',error.text)

    def test_missing_sex_does_not_hide_measured_records(self):
        route=f'/children/{self.fixture.child_id}/health/check-records'
        self.fixture.client.post(route,data={'checked_at':'2026-04-01','weight_kg':'14.8','range_key':'all'})
        response=self.fixture.client.get(route+'?range=all')
        payload=self.payload(response)
        self.assertEqual(payload['weight_values'],[14.8])
        self.assertEqual(payload['growth_reference']['status'],'missing_sex')
        self.assertIn('性別が未登録',response.text)


if __name__ == '__main__':
    unittest.main()
