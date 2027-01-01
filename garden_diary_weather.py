"""Bounded server-side Open-Meteo requests. Never sends child or staff data."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import json
import math
from threading import Lock
from time import monotonic

import httpx
from time_utils import local_today, utc_now, format_jst_datetime

LABELS = {0:'晴れ',1:'晴れ',2:'晴れ時々くもり',3:'くもり',45:'霧',48:'着氷性の霧',
          51:'弱い霧雨',53:'霧雨',55:'強い霧雨',56:'弱い着氷性の霧雨',57:'着氷性の霧雨',
          61:'弱い雨',63:'雨',65:'強い雨',66:'弱い着氷性の雨',67:'着氷性の雨',
          71:'弱い雪',73:'雪',75:'強い雪',77:'霧雪',80:'弱いにわか雨',81:'にわか雨',
          82:'強いにわか雨',85:'弱いにわか雪',86:'にわか雪',95:'雷雨',96:'ひょうを伴う雷雨',99:'強いひょうを伴う雷雨'}
_cache: dict[tuple, tuple[float, dict]] = {}
_lock = Lock()


class WeatherUnavailable(ValueError):
    pass


def get_weather(target: date, latitude: float | None, longitude: float | None, hour: int) -> dict:
    if latitude is None or longitude is None:
        raise WeatherUnavailable('天気の取得地点が未設定です。管理者が「園日誌の設定」で登録してください。手入力でも保存できます。')
    if not all(math.isfinite(n) for n in (latitude, longitude)) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180 or not 0 <= hour <= 23:
        raise WeatherUnavailable('天気の取得地点・時刻の設定を確認してください。')
    today = local_today()
    if target < date(1940, 1, 1) or target > today + timedelta(days=15):
        raise WeatherUnavailable('この日付の天気は取得できません。手入力してください。')
    archive = target < today - timedelta(days=5)
    endpoint = 'https://archive-api.open-meteo.com/v1/archive' if archive else 'https://api.open-meteo.com/v1/forecast'
    key = (target.isoformat(), latitude, longitude, hour, archive)
    # One request at a time per process also coalesces simultaneous first opens.
    with _lock:
        cached = _cache.get(key)
        if cached and cached[0] > monotonic():
            return deepcopy(cached[1])
        params = {'latitude':latitude, 'longitude':longitude, 'hourly':'weather_code',
                  'start_date':target.isoformat(), 'end_date':target.isoformat(), 'timezone':'Asia/Tokyo'}
        if archive:
            params['models'] = 'era5'
        try:
            with httpx.Client(timeout=httpx.Timeout(8, connect=3), follow_redirects=False) as client:
                with client.stream('GET', endpoint, params=params) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > 128_000:
                            raise ValueError('response too large')
            result = json.loads(data)
            if not isinstance(result,dict) or result.get('utc_offset_seconds') != 32400:
                raise ValueError('unexpected timezone')
            at = f'{target.isoformat()}T{hour:02d}:00'
            times = result['hourly']['time']
            codes = result['hourly']['weather_code']
            if not isinstance(times,list) or not isinstance(codes,list) or len(times) != len(codes):
                raise ValueError('invalid hourly data')
            code = codes[times.index(at)]
            if type(code) is not int or code not in LABELS:
                raise ValueError('missing weather code')
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
            raise WeatherUnavailable('天気を取得できませんでした。記載内容は保持しています。時間を置いて再取得するか、手入力してください。') from exc
        value = {'provider':'Open-Meteo','label':LABELS[code], 'code':code,
                 'targetAt':at.replace('T',' ')+' JST','fetchedAt':format_jst_datetime(utc_now())+' JST',
                 'latitude':latitude,'longitude':longitude,'model':True,
                 'dataset':'ERA5 再解析' if archive else '気象モデル（予報を含む）',
                 'url':endpoint, 'attributionUrl':'https://open-meteo.com/', 'license':'CC BY 4.0'}
        now = monotonic()
        for old in [k for k,v in _cache.items() if v[0] <= now]:
            _cache.pop(old,None)
        if len(_cache) >= 256:
            _cache.pop(next(iter(_cache)))
        _cache[key] = (now + 900, deepcopy(value))
        return value
