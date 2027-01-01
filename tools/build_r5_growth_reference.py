"""Extract published P3/P97 data. Maintenance tool; pypdf is not a runtime dependency.

Input: https://mhlw-grants.niph.go.jp/system/files/report_pdf/202427029A-buntan1_0.pdf
Tables 8-1 through 8-4, PDF pages 21-32 (printed pages 41-52).
"""
import argparse
import hashlib
import json
import re
from pathlib import Path

from pypdf import PdfReader

URL = 'https://mhlw-grants.niph.go.jp/system/files/report_pdf/202427029A-buntan1_0.pdf'
EXPECTED_SHA256 = '0f65454096b73cf6c586eb25e1702c5d6a072cc3f649aed52c4dbbee39c50e96'


def extract(path):
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != EXPECTED_SHA256:
        raise ValueError('Source PDF has changed; review it before changing the pinned hash.')
    reader = PdfReader(path)
    result = {'version': 'r5-202427029A-table8-v1', 'survey_year': 2023,
              'source_url': URL, 'source_sha256': digest,
              'age_months': 'elapsed_days * 12 / 365.25',
              'columns': ['age_months', 'p3', 'p97'], 'series': {}}
    for sex, metric, first in [('male', 'weight_kg', 20), ('female', 'weight_kg', 23),
                               ('male', 'height_cm', 26), ('female', 'height_cm', 29)]:
        lines = '\n'.join(p.extract_text() for p in reader.pages[first:first+3]).splitlines()
        full, neonatal = [], []
        for line in lines:
            parts = line.strip().split()
            if len(parts) not in (7, 11) or not all(re.fullmatch(r'-?\d+(?:\.\d+)?', p) for p in parts):
                continue
            nums = list(map(float, parts))
            if len(nums) == 11:
                full.append([nums[0], nums[4], nums[10]])
            elif metric == 'weight_kg' and all('.' in p for p in parts) and len(neonatal) < 5:
                neonatal.append([len(neonatal) * 12 / 365.25, nums[0], nums[-1]])
        if metric == 'weight_kg':
            assert len(neonatal) == 5 and len(full) == 111
            segments = [neonatal + full]
        else:
            assert len(full) == 111
            boundary = [i for i, row in enumerate(full) if row[0] == 24]
            assert len(boundary) == 2 and boundary[1] == boundary[0] + 1
            assert all(abs(full[boundary[0]][i] - full[boundary[1]][i] - .8) < 1e-8 for i in (1,2))
            # 0.25 and 0.50 months are blank in the source; do not bridge them.
            segments = [[full[0]], full[1:boundary[1]], full[boundary[1]:]]
        result['series'].setdefault(sex, {})[metric] = segments
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pdf', type=Path)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1]/'reference_data/growth-reference-r5.json')
    args = parser.parse_args()
    result = extract(args.pdf)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps({'output': str(args.output), 'source_sha256': result['source_sha256'],
                      'rows': {sex: {m: sum(map(len,s)) for m,s in v.items()} for sex,v in result['series'].items()}}, indent=2))
