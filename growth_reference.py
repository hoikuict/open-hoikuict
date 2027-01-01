"""2023 Japanese infant growth reference, published P3-P97 values.

Use the detailed supplementary tables, not age-group averages or inferred sigmas.
The tabulated centiles are linearly interpolated only within each published segment.
Height has separate recumbent/standing segments at 24 reference months. The blank
height values between birth and 0.75 months and ages above 75 months stay missing.
"""
from __future__ import annotations

import json
import logging
import math
from bisect import bisect_left
from calendar import monthrange
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Iterable

DATA_PATH = Path(__file__).resolve().parent / 'reference_data' / 'growth-reference-r5.json'
SOURCE_URL = 'https://www.cfa.go.jp/policies/boshihoken/r5-nyuuyoujityousa/'
DETAIL_SOURCE_URL = 'https://mhlw-grants.niph.go.jp/system/files/report_pdf/202427029A-buntan1_0.pdf'
SOURCE_LABEL = 'こども家庭庁「令和5年乳幼児身体発育調査」'
MONTH_DAYS = 365.25 / 12
DAY_MS = 86_400_000
METRICS = ('height_cm', 'weight_kg')
logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def load_reference() -> dict | None:
    """A missing/broken reference must not prevent access to measured records."""
    try:
        data = json.loads(DATA_PATH.read_text(encoding='utf-8'))
        if data['version'] != 'r5-202427029A-table8-v1':
            raise ValueError('Unsupported growth reference version')
        for sex in ('male', 'female'):
            for metric in METRICS:
                segments = data['series'][sex][metric]
                if not segments:
                    raise ValueError('Empty reference')
                for rows in segments:
                    if not rows:
                        raise ValueError('Empty segment')
                    previous = -1
                    for row in rows:
                        if len(row) != 3 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in row):
                            raise ValueError('Invalid centile row')
                        age, low, high = row
                        if not previous < age <= 75 or not 0 < low < high:
                            raise ValueError('Invalid centile bounds')
                        previous = age
        return data
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning('Growth reference unavailable; showing measured records only.')
        return None


def age_months(birth_date: date, measured_at: date) -> float:
    # This is the time scale specified by the authors (technical report p.23).
    return (measured_at - birth_date).days / MONTH_DAYS


def _interpolate(rows: list, age: float) -> list[float] | None:
    if age < rows[0][0] or age > rows[-1][0]:
        return None
    i = bisect_left([row[0] for row in rows], age)
    if rows[i][0] == age:
        return list(rows[i][1:])
    before, after = rows[i-1], rows[i]
    fraction = (age - before[0]) / (after[0] - before[0])
    return [before[n] + fraction * (after[n] - before[n]) for n in (1, 2)]


def reference_range(segments: list, age: float) -> list[float] | None:
    # At the duplicate 24-month point, the later (standing-height) segment wins.
    for rows in reversed(segments):
        bounds = _interpolate(rows, age)
        if bounds is not None:
            return [round(value, 4) for value in bounds]
    return None


def _calendar_age(birth_date: date, measured_at: date) -> str:
    if measured_at < birth_date:
        return '生年月日より前'
    months = (measured_at.year - birth_date.year) * 12 + measured_at.month - birth_date.month
    # Clamp month-end anniversaries, including Feb 29 in a non-leap year.
    anniversary_day = min(birth_date.day, monthrange(measured_at.year, measured_at.month)[1])
    if measured_at.day < anniversary_day:
        months -= 1
    return f'{months // 12}歳{months % 12}か月'


def _timestamp(day: date) -> float:
    return (day - date(1970, 1, 1)).days * DAY_MS


def _clip_segments(segments: list, birth_date: date, start: float, end: float) -> list:
    clipped = []
    for rows in segments:
        left, right = max(start, rows[0][0]), min(end, rows[-1][0])
        if left > right:
            continue
        ages = sorted({left, right, *(row[0] for row in rows if left < row[0] < right)})
        clipped.append([
            {'x': _timestamp(birth_date) + age * MONTH_DAYS * DAY_MS,
             'lower': round(_interpolate(rows, age)[0], 4),
             'upper': round(_interpolate(rows, age)[1], 4)}
            for age in ages
        ])
    return clipped


def build_growth_reference(dates: Iterable[date], *, birth_date: date | None, sex: str) -> dict:
    dates = list(dates)
    result = {
        'status': 'available', 'source_label': SOURCE_LABEL, 'source_url': SOURCE_URL,
        'detail_source_url': DETAIL_SOURCE_URL,
        'sex_label': {'male': '男子', 'female': '女子'}.get(sex, '性別未登録'),
        'birth_date': birth_date.isoformat() if birth_date else None,
        'measurements': [], 'curves': {metric: [] for metric in METRICS},
    }
    result['measurements'] = [
        {'age_label': _calendar_age(birth_date, day) if birth_date else '月齢不明',
         'height_cm': None, 'weight_kg': None} for day in dates
    ]
    if not birth_date:
        result['status'] = 'missing_birth_date'
        return result
    if sex not in ('male', 'female'):
        result['status'] = 'missing_sex'
        return result
    data = load_reference()
    if data is None:
        result['status'] = 'unavailable'
        return result
    result['version'] = data['version']
    if not dates:
        result['status'] = 'empty'
        return result
    series = data['series'][sex]
    for item, day in zip(result['measurements'], dates):
        for metric in METRICS:
            item[metric] = reference_range(series[metric], age_months(birth_date, day))
    start, end = age_months(birth_date, min(dates)), age_months(birth_date, max(dates))
    if start == end:
        start -= 30 / MONTH_DAYS
        end += 30 / MONTH_DAYS
    for metric in METRICS:
        result['curves'][metric] = _clip_segments(series[metric], birth_date, start, end)
    if any(item[metric] is None for item in result['measurements'] for metric in METRICS):
        result['status'] = 'partial' if any(item[m] is not None for item in result['measurements'] for m in METRICS) else 'out_of_range'
    return result
