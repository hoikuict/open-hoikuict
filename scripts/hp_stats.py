"""公式サイトの日別集計。例 python scripts/hp_stats.py --days 7

CLOUDFLARE_ZONE_ID は hoikuict.net のゾーンID、CLOUDFLARE_API_TOKEN は
そのゾーンの Analytics Read 権限を持つトークンを指定する。
"""
import argparse
from datetime import date, datetime, time, timedelta, timezone
from http.client import HTTPException, HTTPSConnection
import json
import os
import re
import sys


JST = timezone(timedelta(hours=9))
DAY = timedelta(days=1)
EVENTS = (
    ("GET", "/hp-events/visitor", 200),
    ("POST", "/hp-events/guide", 204),
    ("GET", "/get/windows", 302),
    ("GET", "/get/windows", 403),
)

# Limit each query to one JST day. Only request aggregate counts for the
# four method/path/status combinations. Exclude internal Workers subrequests.
# https://developers.cloudflare.com/analytics/graphql-api/features/filtering/
FILTERS = " ".join(
    f'{{clientRequestHttpMethodName: "{method}", clientRequestPath: "{path}", edgeResponseStatus: {status}}}'
    for method, path, status in EVENTS
)
QUERY = """
query HomeStats($zoneTag: string, $start: Time, $end: Time) {
  viewer {
    zones(filter: {zoneTag: $zoneTag}) {
      httpRequestsAdaptiveGroups(limit: 4, filter: {
        datetime_geq: $start, datetime_lt: $end,
        clientRequestHttpHost: "open.hoikuict.net", requestSource: "eyeball",
        OR: [%s]
      }) {
        count
        dimensions { clientRequestHttpMethodName clientRequestPath edgeResponseStatus }
      }
    }
  }
}
""" % FILTERS


def parse_counts(payload):
    if not isinstance(payload, dict) or payload.get("errors"):
        raise ValueError("Cloudflare rejected the request")
    zones = payload["data"]["viewer"]["zones"]
    if not isinstance(zones, list) or len(zones) != 1:
        raise ValueError("Expected one zone")
    rows = zones[0]["httpRequestsAdaptiveGroups"]
    if not isinstance(rows, list):
        raise ValueError("Missing results")
    counts = {}
    for row in rows:
        dim = row["dimensions"]
        event = (dim["clientRequestHttpMethodName"], dim["clientRequestPath"], dim["edgeResponseStatus"])
        count = row["count"]
        if event not in EVENTS or event in counts or type(count) is not int or count < 0:
            raise ValueError("Unexpected result")
        counts[event] = count
    return tuple(counts.get(event, 0) for event in EVENTS)


def utc_stamp(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_day(day, now, zone_id, token):
    start = datetime.combine(day, time.min, tzinfo=JST)
    variables = {"zoneTag": zone_id, "start": utc_stamp(start), "end": utc_stamp(min(now, start + DAY))}
    # Exclude acceptance checks made before the links went live.
    if day == date(2026, 12, 27):
        variables["start"] = utc_stamp(start.replace(hour=15, minute=19))
    body = json.dumps({"query": " ".join(QUERY.split()), "variables": variables})
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"}
    # Keep the credential on the Cloudflare API origin, even on redirects.
    connection = HTTPSConnection("api.cloudflare.com", timeout=20)
    try:
        connection.request("POST", "/client/v4/graphql", body, headers)
        response = connection.getresponse()
        if response.status != 200:
            raise HTTPException()
        return parse_counts(json.load(response))
    finally:
        connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=1, help="最終日を含む日数（1～31、既定は1）")
    parser.add_argument("--end", type=date.fromisoformat, metavar="YYYY-MM-DD", help="集計最終日（既定は日本時間の今日）")
    args = parser.parse_args(argv)
    now = datetime.now(JST)
    end = args.end or now.date()
    if not 1 <= args.days <= 31 or end > now.date() or end.year < 2000:
        parser.error("過去または今日を最終日として、1～31日間を指定してください。")
    zone_id = os.getenv("CLOUDFLARE_ZONE_ID", "").strip()
    token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", zone_id) or not re.fullmatch(r"[!-~]+", token):
        parser.error("hoikuict.net の CLOUDFLARE_ZONE_ID と CLOUDFLARE_API_TOKEN を環境変数に設定してください。")

    totals = [0] * len(EVENTS)
    lines = []
    for offset in reversed(range(args.days)):
        day = end - offset * DAY
        try:
            counts = fetch_day(day, now, zone_id, token)
        except (HTTPException, OSError, ValueError, KeyError, TypeError):
            # Do not print server responses, request details or credentials.
            print(f"{day} の取得に失敗しました。通信、ゾーンの分析閲覧権限、集計可能期間を確認してください。", file=sys.stderr)
            return 1
        lines.append(f"{day}  " + "  ".join(f"{value:12,}" for value in counts))
        totals = [total + value for total, value in zip(totals, counts)]

    print("open.hoikuict.net  日別の推計件数（日本時間）")
    print("日付        ブラウザー数  案内クリック   EXEクリック       EXE拒否")
    print(*lines, sep="\n")
    if args.days > 1:
        print("延べ合計    " + "  ".join(f"{value:12,}" for value in totals))
    print("同じブラウザーも日をまたぐと再集計します。EXEクリックは配布先への転送回数で、取得完了は確認できません。")
    if end == now.date():
        print(f"本日は {now:%H:%M:%S} までの速報値です。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
