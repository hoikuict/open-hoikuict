"""Static, disconnected preview made from the verified production templates.

No business application, database, or network client is imported.
"""
from pathlib import Path
from types import SimpleNamespace as NS
from datetime import date, datetime
import ast
import hashlib
import json
import re
import shutil

from jinja2 import Environment, DictLoader, ChainableUndefined, select_autoescape
from lxml import html

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SOURCE = ROOT / '.local-dev/calendar-birthday-rollout-20261206/source'
OUT = HERE / 'dist'
OUT.mkdir(exist_ok=True)
(OUT / 'assets').mkdir(exist_ok=True)
baseline = json.loads((HERE / 'live-baseline.json').read_text(encoding='utf-8'))
hashes = {}


def read(name):
    text = (SOURCE / name).read_text(encoding='utf-8')
    digest = hashlib.sha256(text.encode()).hexdigest()
    if name in baseline['hashes']:
        assert digest == baseline['hashes'][name], name
    hashes[name] = digest
    return text


# Use production includes as well as top-level pages. Record every source read.
templates = {}
queue = ['base.html', 'portal/index.html', 'settings/index.html',
         'plan_docs/documents/detail.html', 'plan_docs/reflections/review.html']
while queue:
    name = queue.pop()
    if name in templates:
        continue
    value = read('templates/' + name)
    templates[name] = value
    queue += re.findall(r'{%\s*(?:include|extends|from)\s+[\'"]([^\'"]+)', value)

base = templates['base.html']
plan_css = re.search(r'<style>\s*(\.plan-docs-content\s*\{.*?)</style>', base, re.S).group(1)
(OUT / 'assets/plan-base.css').write_text(plan_css, encoding='utf-8')
for name in ('sidebar-preferences', 'timeline-home', 'reflection-review',
             'daily-reflection-whole', 'daily-plan-review', 'daily-plan-print', 'document-search'):
    (OUT / f'assets/{name}.css').write_text(read(f'static/css/{name}.css'), encoding='utf-8')
shutil.copyfile(ROOT / 'tools/calendar-birthday-preview/assets/tailwind.js', OUT / 'assets/tailwind.js')

env = Environment(loader=DictLoader(templates), autoescape=select_autoescape(default=True), undefined=ChainableUndefined)
env.filters['jst_datetime'] = lambda value, fmt='%Y-%m-%d %H:%M': value.strftime(fmt) if value else ''
env.globals.update(static_asset_url=lambda p: 'assets/' + Path(p).name,
                   parent_enrollment_enabled=lambda: True)

# Reuse only literal fictional activity descriptions from an earlier mock.
old_tree = ast.parse((ROOT / 'tools/daily-reflection-whole-preview/build.py').read_text(encoding='utf-8'))
activities = next(ast.literal_eval(n.value) for n in ast.walk(old_tree)
                  if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'activities' for t in n.targets))
columns = [('children', '子どもの様子'), ('support', '保育士の援助'), ('considerations', '配慮事項')]
rows = [NS(row_key=f'r{i}', order=i, start_time=row[0], label=row[1],
           cells={key: NS(body=body, needs_confirmation=False, editor_note='')
                  for (key, _), body in zip(columns, row[2:])}) for i, row in enumerate(activities)]
doc = NS(id=201, title='2026年12月8日 日案（さくら組）', nursery_label='見本保育園',
         classroom_label='さくら組・3歳児', classroom_ref='さくら組', owner_name='見本 みどり',
         document_type=NS(value='daily_plan'), document_type_label='日案', school_year=2026,
         target_month=None, target_week=None, target_date='2026-12-08', weekly_sheet=None,
         daily_revision_phase='approved', can_edit_body=False, confirmation_items=[],
         status=NS(value='approved'), status_label='承認済み',
         sections=[NS(section_key=k, title=t, body=b, needs_confirmation=False, evidence_tags=['入力'], editor_note='')
                   for k, t, b in [('daily_goal', 'ねらい', '身近な自然に触れ、友だちと気づきや思いを伝え合う。'),
                                   ('daily_content', '内容', '落ち葉や木の実の色・形を見比べ、お店屋さんごっこへつなげる。'),
                                   ('daily_notes', '引継ぎ・連絡事項', '翌日も作品を使って遊べるよう、保管場所を共有する。')]],
         schedule=NS(layout='daily_timeline', columns=[NS(key=k, title=t) for k, t in columns], rows=rows))
approval = NS(actor_name='見本 みどり', decided_at=datetime(2026, 12, 7, 15, 30))
reason_labels = {'weather': '天候', 'condition': '子どもの様子', 'safety': '安全上の理由', 'other': 'その他'}
impact_labels = {'minor': '軽微', 'major': '重大'}
roles = {'a': '見本 はなこ', 'b': '見本 あおい', 'c': '見本 たろう', 'support': '見本 さき', 'admin': '見本 みどり'}


def context(role='a'):
    admin = role == 'admin'
    user = NS(is_admin=admin, can_edit=True, actor_ref='staff:' + role, staff_id=role,
              name=roles[role], role_label='管理者' if admin else '編集可', can_manage_child_records=True)
    return dict(current_user=user, user=user, current_parent_user=None,
                request=NS(url=NS(path='/'), state=NS(csrf_token=''), query_params={}),
                staff_record=NS(display_name=roles[role], calendar_role_label='管理者' if admin else '職員', staff_role='admin' if admin else 'can_edit'),
                portal_date='2026年12月8日（火）', target_date=date(2026, 12, 8), greeting='おつかれさまです', updated_time='16:40',
                assignment_names=[] if admin else ['ひまわり組' if role == 'c' else 'さくら組'],
                present_count=8, attention_count=1, attention_url='/staff/attention',
                can_show_all=True, show_all=False, returned_documents=[], plan_notifications=[],
                approval_queue=[], approval_queue_count=0, approval_queue_errors=[],
                attendance_summaries=[NS(classroom_name='ひまわり組' if role == 'c' else 'さくら組',
                    attention_count=1, alarm_count=0, enrolled_count=18, checked_in_count=16,
                    present_count=8, checked_out_count=8, absent_count=2, not_checked_in_count=0,
                    missing_punch_count=0, attendance_url='/attendance-checks/')],
                schedule_items=[NS(time_label='16:45', title='職員打ち合わせ', calendar_name='園の予定',
                                   calendar_color='#6366f1', location='職員室', state='upcoming')],
                next_schedule=NS(time_label='16:45', title='職員打ち合わせ'),
                timeline_messages=[NS(id=i, author_name=name, activity_at=datetime(2026, 12, 8, 14, 0),
                                      activity_is_reply=False, short_activity_time='14:00', is_deleted=False,
                                      attachments=[], display_body=body, reply_count=1)
                                   for i, name, body in [(1, '見本 みどり', '明日の散歩の行き先を確認してください。'),
                                                         (2, '見本 あおい', '作品は棚の上に保管しています。明日の遊びに使います。')]],
                class_kiosk_admin_url='/settings/class-kiosk', restore_enabled=True,
                document=doc, annual_boot=None, monthly_boot=None, can_edit_document=True,
                approval_details=approval, daily_plan_can_edit=False, lock_version=1,
                daily_revision=NS(phase='approved', history=[NS(label='計画を承認', actor='見本 みどり', at=approval.decided_at, comment='', fields=[])]),
                execution_changes=[], reason_labels=reason_labels, impact_labels=impact_labels,
                changed_at_default='2026-12-08T10:00', reflection_reminder_time='16:30', revisions=[])


contracts = {}


def sanitize(markup, name):
    tree = html.fragment_fromstring(markup, create_parent='div')
    for el in tree.xpath('.//script|.//link'):
        el.getparent().remove(el)
    for el in tree.iter():
        for key in list(el.attrib):
            if key.startswith('hx-') or key.startswith('on'):
                del el.attrib[key]
    for el in tree.xpath('.//form'):
        el.set('data-original-action', el.get('action', ''))
        el.set('action', '#')
        el.set('novalidate', '')
    for el in tree.xpath('.//a[@href]'):
        if not el.get('href').startswith('#'):
            el.set('data-original-href', el.get('href'))
            el.set('href', '#')
        el.attrib.pop('target', None)
    contracts[name] = [dict(tag=e.tag, name=e.get('name'), maxlength=e.get('maxlength'), type=e.get('type'))
                       for e in tree.xpath('.//input|.//textarea|.//select')]
    return ''.join(html.tostring(e, encoding='unicode') for e in tree)


# Actual production shell, with safe static behavior supplied by preview.js.
templates['preview-shell.html'] = '{% extends "base.html" %}{% block content %}<div id="screen"></div>{% endblock %}'
shell_tree = html.fromstring(env.get_template('preview-shell.html').render(**context()))
for el in shell_tree.xpath('//script'):
    el.getparent().remove(el)
for el in shell_tree.iter():
    for key in list(el.attrib):
        if key.startswith('hx-') or key.startswith('on'):
            del el.attrib[key]
for link in shell_tree.xpath('//link[@href]'):
    link.set('href', 'assets/' + Path(link.get('href')).name)
for form in shell_tree.xpath('//form'):
    form.set('action', '#')
for a in shell_tree.xpath('//a[@href]'):
    a.set('data-original-href', a.get('href'))
    a.set('href', '#')
    a.attrib.pop('target', None)
head = shell_tree.find('head')
head.find('title').text = '日案の反省・提出忘れ防止 | 確認用モック r1'
head.insert(0, html.Element('meta', attrib={'http-equiv': 'Content-Security-Policy', 'content':
    "default-src 'none'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; form-action 'none'; base-uri 'none'; object-src 'none'"}))
for css in ('plan-base', 'timeline-home', 'reflection-review', 'daily-reflection-whole', 'daily-plan-review', 'daily-plan-print', 'document-search'):
    head.append(html.Element('link', rel='stylesheet', href=f'assets/{css}.css'))
head.append(html.Element('link', rel='stylesheet', href='preview.css'))
head.append(html.Element('script', src='assets/tailwind.js'))
head.append(html.Element('script', src='preview.js', defer='defer'))
body = shell_tree.find('body')
body.insert(0, html.fragment_fromstring((HERE / 'workbench.html').read_text(encoding='utf-8')))
for chunk in html.fragments_fromstring('<div id="toast" role="status" hidden></div><dialog id="leave-dialog"><h2>入力途中の内容があります</h2><p>保存されていない入力を破棄して移動しますか？</p><div class="mock-actions"><button id="stay">入力を続ける</button><button id="discard" class="mock-primary">破棄して移動</button></div></dialog>'):
    body.append(chunk)

# Render complete business pages using the production templates into inert templates.
templates['base.html'] = '{% block head %}{% endblock %}{% block content %}{% endblock %}{% block body_end %}{% endblock %}'
env.loader = DictLoader(templates)
env.cache.clear()


def add(name, template, ctx):
    markup = sanitize(env.get_template(template).render(**ctx), name)
    el = html.Element('template', id='view-' + name)
    for child in html.fragments_fromstring(markup):
        el.append(child)
    body.append(el)


for role in roles:
    add('home-' + role, 'portal/index.html', context(role))
for role in ('a', 'admin'):
    add('settings-' + role, 'settings/index.html', context(role))
    for status in ('draft', 'pending', 'approved', 'returned', 'withdrawn'):
        ctx = context(role)
        locked = status in ('pending', 'approved')
        ctx.update(reflection=NS(body='見本の反省', submitted_at=datetime(2026, 12, 8, 16, 40) if locked else None),
                   reflection_state='submitted' if locked else 'draft', reflection_state_label='振り返り下書き',
                   reflection_review=NS(label={'draft': '下書き', 'pending': '承認待ち', 'approved': '承認済み', 'returned': '差戻し', 'withdrawn': '取下げ'}[status],
                                        locked=locked, version=1, review_id=None if status == 'draft' else 11))
        add('detail-' + role + '-' + status, 'plan_docs/documents/detail.html', ctx)
    for status in ('confirm', 'pending', 'approved', 'returned', 'withdrawn'):
        ctx = context(role)
        review = None if status == 'confirm' else NS(id=11, status=status, requested_by='staff:a', requested_by_name='見本 はなこ',
                 created_at=datetime(2026, 12, 8, 16, 40), decided_by_name='見本 みどり' if status in ('returned', 'approved') else '',
                 decided_at=datetime(2026, 12, 8, 16, 50), decision_comment='')
        ctx.update(review=review, snapshot=dict(title='日案の振り返り（さくら組・2026-12-08）', classroom='さくら組', owner='見本 みどり', period=-1, columns=['振り返り'], values=['見本の反省']),
                   state=NS(review_id=11, status=status, version=1), error='', history=[],
                   labels={'pending': '承認待ち', 'approved': '承認済み', 'returned': '差戻し', 'withdrawn': '取下げ'},
                   input_url='/plans/documents/201#daily-reflection-heading',
                   daily_plan=NS(approval=approval, execution_changes=[], reason_labels=reason_labels, impact_labels=impact_labels))
        add('review-' + role + '-' + status, 'plan_docs/reflections/review.html', ctx)

for fname in ('preview.js', 'preview.css'):
    shutil.copyfile(HERE / fname, OUT / fname)
(OUT / 'index.html').write_text('<!doctype html>\n' + html.tostring(shell_tree, encoding='unicode'), encoding='utf-8')
(HERE / 'baseline.json').write_text(json.dumps(dict(revision='r1', production_commit=baseline['commit'],
    live_verified_files=baseline['hashes'], source_sha256=hashes, synthetic_data_only=True,
    application_or_database_imports=False, schedule_rows=len(rows), field_contracts=contracts), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps({'templates': len(contracts), 'schedule_rows': len(rows), 'production_commit': baseline['commit']}))
