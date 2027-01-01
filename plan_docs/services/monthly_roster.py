"""Reconcile draft rosters without deleting a former child's text or provenance."""
from copy import deepcopy
from datetime import date

from fastapi import HTTPException
from sqlmodel import select

from models import Child
from .monthly_library import PERSONAL, month_date, new_sheet
from .monthly_merge import wire_cell


def reconcile_roster(session, classroom, sheet, target_month, *, include_new=True):
    result = deepcopy(sheet)
    if sheet['age'] >= 3:
        return result
    children = {child['ref']: child for child in
                [*sheet['children'], *sheet.get('withdrawn_children', [])]}
    if include_new:
        for child in new_sheet(session, classroom, target_month, sheet['age'])['children']:
            children.setdefault(child['ref'], child)
    ids = [int(ref.split(':')[1]) for ref in children if ref.startswith('child:')]
    live = {f'child:{child.id}': child for child in session.exec(
        select(Child).where(Child.id.in_(ids))).all()} if ids else {}
    target = month_date(target_month)
    result['children'], withdrawn = [], []
    for ref, saved_child in children.items():
        child = deepcopy(saved_child)
        current = live.get(ref)
        # A class transfer or missing master record is not evidence of withdrawal.
        withdrawn_on = current.withdrawal_date if current else None
        if current is None and child.get('withdrawal_date'):
            withdrawn_on = date.fromisoformat(child['withdrawal_date'])
        if withdrawn_on and withdrawn_on < target:
            child['withdrawal_date'] = withdrawn_on.isoformat()
            withdrawn.append(child)
        else:
            child.pop('withdrawal_date', None)
            result['children'].append(child)
    if withdrawn:
        result['withdrawn_children'] = withdrawn
    else:
        result.pop('withdrawn_children', None)
    return result


def withdrawn_keys(sheet):
    return {f"{child['ref']}:{suffix}" for child in sheet.get('withdrawn_children', [])
            for suffix, _ in PERSONAL}


def active_save_input(payload, sheet, *, baseline=None):
    """Do not interpret an omitted readonly cell as deletion or silently drop a stale edit."""
    keys = withdrawn_keys(sheet)
    reference = sheet['fields'] if baseline is None else baseline
    checked = keys if baseline is not None else keys & payload.fields.keys()
    for key in checked:
        incoming = payload.fields.get(key)
        value = incoming.model_dump() if incoming is not None else None
        if wire_cell(value) != wire_cell(reference.get(key)):
            raise HTTPException(409, '退園日の変更により入力対象が変わりました。入力はこの画面に残っています。'
                                '変更した文章を控えてから、月案を開き直してください。対象外の保存済み文章は保持しています。')
    return payload.model_copy(update={'fields': {k: v for k, v in payload.fields.items() if k not in keys}})


def retain_withdrawn_fields(sheet, active_fields):
    return {k: deepcopy(v) for k, v in sheet['fields'].items() if k in withdrawn_keys(sheet)} | active_fields
