"""Test the public website counters with synthetic Cloudflare responses only."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
import io
import json
import os
import unittest
from unittest.mock import patch

from scripts import hp_stats as stats


ZONE = "b" * 32
TOKEN = "example-token"
ENV = {"CLOUDFLARE_ZONE_ID": ZONE, "CLOUDFLARE_API_TOKEN": TOKEN}


def event(method, path, status, count):
    return {"count": count, "dimensions": {
        "clientRequestHttpMethodName": method, "clientRequestPath": path, "edgeResponseStatus": status,
    }}


def response(*rows):
    return {"data": {"viewer": {"zones": [{"httpRequestsAdaptiveGroups": list(rows)}]}}, "errors": None}


class StatsTests(unittest.TestCase):
    def setUp(self):
        connection = patch.object(stats, "HTTPSConnection")
        self.factory = connection.start()
        self.addCleanup(connection.stop)
        self.connection = self.factory.return_value
        self.http = self.connection.getresponse.return_value
        self.http.status = 200
        self.http.read.return_value = json.dumps(response()).encode()

    def test_request_is_restricted_to_four_events_and_one_jst_day(self):
        now = datetime(2026, 1, 2, 8, 5, 6, tzinfo=stats.JST)
        self.assertEqual(stats.fetch_day(date(2026, 1, 1), now, ZONE, TOKEN), (0, 0, 0, 0))
        self.factory.assert_called_once_with("api.cloudflare.com", timeout=20)
        method, path, body, headers = self.connection.request.call_args.args
        self.assertEqual((method, path), ("POST", "/client/v4/graphql"))
        self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
        self.assertNotIn(TOKEN, body)
        payload = json.loads(body)
        self.assertEqual(payload["variables"], {
            "zoneTag": ZONE, "start": "2025-12-31T15:00:00Z", "end": "2026-01-01T15:00:00Z",
        })
        query = payload["query"]
        self.assertIn("zones(filter: {zoneTag: $zoneTag})", query)
        self.assertIn('clientRequestHttpHost: "open.hoikuict.net", requestSource: "eyeball"', query)
        self.assertIn("datetime_geq: $start, datetime_lt: $end", query)
        self.assertEqual(query.count("edgeResponseStatus:"), 4)
        for method, path, status in (("GET", "/hp-events/visitor", 200), ("POST", "/hp-events/guide", 204),
                                     ("GET", "/get/windows", 302), ("GET", "/get/windows", 403)):
            self.assertIn(f'clientRequestHttpMethodName: "{method}", clientRequestPath: "{path}", edgeResponseStatus: {status}', query)
        self.connection.close.assert_called_once()
        stats.fetch_day(now.date(), now, ZONE, TOKEN)
        self.assertEqual(json.loads(self.connection.request.call_args.args[2])["variables"]["end"], "2026-01-01T23:05:06Z")

    def test_daily_report_keeps_rejections_separate_and_fills_missing_events(self):
        first = response(event("GET", "/get/windows", 403, 3), event("GET", "/hp-events/visitor", 200, 50),
                         event("GET", "/get/windows", 302, 8), event("POST", "/hp-events/guide", 204, 12))
        second = response(event("POST", "/hp-events/guide", 204, 2))
        self.http.read.side_effect = [json.dumps(day).encode() for day in (first, second)]
        output = io.StringIO()
        with patch.dict(os.environ, ENV), redirect_stdout(output):
            self.assertEqual(stats.main(["--end", "2026-01-02", "--days", "2"]), 0)
        report = " ".join(output.getvalue().split())
        self.assertIn("推計", report)
        self.assertIn("2026-01-01 50 12 8 3 2026-01-02 0 2 0 0 延べ合計 50 14 8 3", report)
        self.assertNotIn(TOKEN, report)

    def test_rollout_probes_excluded_from_the_first_day(self):
        stats.fetch_day(date(2026, 12, 27), datetime(2026, 12, 28, tzinfo=stats.JST), ZONE, TOKEN)
        variables = json.loads(self.connection.request.call_args.args[2])["variables"]
        self.assertEqual(variables["start"], "2026-12-27T06:19:00Z")
        self.assertEqual(variables["end"], "2026-12-27T15:00:00Z")

    def test_no_misleading_zeroes_or_private_error_data(self):
        for status, data in ((403, {}), (302, {}), (200, {"errors": [{"message": TOKEN}]}),
                             (200, {"data": {"viewer": {"zones": []}}}),
                             (200, response(event("GET", "/get/windows", 302, -1))),
                             (200, response(event("GET", "/get/windows", 200, 10)))):
            with self.subTest(status=status):
                self.http.status = status
                self.http.read.return_value = json.dumps(data).encode()
                output, errors = io.StringIO(), io.StringIO()
                with patch.dict(os.environ, ENV), redirect_stdout(output), redirect_stderr(errors):
                    self.assertEqual(stats.main(["--end", "2026-01-01"]), 1)
                self.assertFalse(output.getvalue())
                self.assertNotIn(TOKEN, errors.getvalue())
                self.assertNotIn(ZONE, errors.getvalue())

    def test_invalid_input_never_sends_a_request(self):
        for env, args in (({}, []), (ENV, ["--days", "0"]), (ENV, ["--end", "9999-12-31"])):
            with patch.dict(os.environ, env, clear=True), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                stats.main(args)
        self.factory.assert_not_called()
