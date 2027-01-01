from datetime import date

import pytest
from sqlalchemy import event
from sqlmodel import SQLModel, Session, create_engine, select

import database
from child_profile_changes import apply_child_profile_payload, child_data_from_child
from models import Child, ChildAllergy, ChildHealthProfile, Family, Guardian, ParentAccount, ParentChildLink


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    event.listen(engine, "connect", database._set_sqlite_connection_pragmas)
    monkeypatch.setattr(database, "engine", engine)
    try:
        database._enable_sqlite_wal()
        SQLModel.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()


def _child(name="一郎", **values):
    return Child(
        last_name="検証", first_name=name, last_name_kana="ケンショウ", first_name_kana="テスト",
        birth_date=date(2020, 3, 1), enrollment_date=date(2024, 4, 1), **values,
    )


def _siblings(session, difference):
    account = ParentAccount(display_name="連絡担当", email="shared@example.invalid")
    first = _child(home_address="旧住所", home_phone="03-0000-0001")
    second = _child("二郎", home_address=first.home_address, home_phone=first.home_phone)
    if difference == "address":
        second.home_address = None
    if difference == "phone":
        second.home_phone = "03-0000-0002"
    session.add_all([account, first, second])
    session.flush()
    for child in (first, second):
        session.add(ParentChildLink(parent_account_id=account.id, child_id=child.id))
        if child is first and difference == "second_only":
            continue
        session.add(Guardian(
            child_id=child.id, last_name="検証", first_name="祖母", order=3, relationship="祖母",
            phone="090-0000-0002" if difference == "guardian" and child is second else "090-0000-0001",
        ))
    session.commit()


@pytest.mark.parametrize("difference", ["second_only", "guardian", "address", "phone"])
def test_legacy_siblings_with_different_contacts_are_left_for_review(ledger, difference, caplog):
    def snapshot(session):
        return {
            model.__tablename__: [record.model_dump() for record in session.exec(select(model).order_by(model.id))]
            for model in (Child, Guardian, ParentAccount, ParentChildLink)
        }

    with Session(ledger) as session:
        _siblings(session, difference)
        original = snapshot(session)

    for _ in range(2):
        database.bootstrap_family_records()
        with Session(ledger) as session:
            assert not session.exec(select(Family)).all()
            assert snapshot(session) == original
    assert "園児ID=[1, 2]" in caplog.text
    assert "090-0000-" not in caplog.text
    assert "旧住所" not in caplog.text


def test_matching_legacy_siblings_still_migrate_once(ledger):
    with Session(ledger) as session:
        _siblings(session, None)
    for _ in range(2):
        database.bootstrap_family_records()
    with Session(ledger) as session:
        family = session.exec(select(Family)).one()
        assert family.home_address == "旧住所"
        assert family.guardian_profiles()[0]["phone"] == "090-0000-0001"
        assert session.exec(select(Child.family_id)).all() == [family.id, family.id]
        assert session.exec(select(ParentAccount.family_id)).one() == family.id
        assert len(session.exec(select(Guardian)).all()) == 2
        assert len(session.exec(select(ParentChildLink)).all()) == 2


def test_review_hold_does_not_block_other_families_or_change_access(ledger):
    with Session(ledger) as session:
        _siblings(session, "second_only")
        session.add(_child("別世帯"))
        session.commit()
    for _ in range(2):
        database.bootstrap_family_records()
    with Session(ledger) as session:
        family = session.exec(select(Family)).one()
        assert session.exec(select(Child.family_id).order_by(Child.id)).all() == [None, None, family.id]
        assert session.exec(select(ParentAccount.family_id)).one() is None
        assert session.exec(select(ParentChildLink.child_id).order_by(ParentChildLink.child_id)).all() == [1, 2]
        assert session.exec(select(Guardian.child_id)).one() == 2


@pytest.mark.parametrize("extra_data", [None, {}, {"medical_notes": ""}, {"medical_notes": "旧記録"}])
def test_existing_health_history_and_attribution_survive_restarts(ledger, extra_data):
    with Session(ledger) as session:
        child = _child(extra_data=extra_data)
        session.add(child)
        session.flush()
        profile = ChildHealthProfile(child_id=child.id, medical_history="現行の既往歴", updated_by="記録担当")
        session.add(profile)
        session.commit()
        session.refresh(profile)
        original = profile.model_dump()
    for _ in range(2):
        database.bootstrap_health_records()
        with Session(ledger) as session:
            assert session.exec(select(ChildHealthProfile)).one().model_dump() == original
            assert session.exec(select(Child)).one().extra_data == extra_data


def test_legacy_note_without_allergies_is_committed_on_its_own(ledger):
    with Session(ledger) as session:
        session.add(_child(extra_data={"medical_notes": "医療メモのみ"}))
        session.commit()
    for _ in range(2):
        database.bootstrap_health_records()
        with Session(ledger) as session:
            assert session.exec(select(ChildHealthProfile.medical_history)).one() == "医療メモのみ"


def test_importing_legacy_health_notes_does_not_reactivate_allergies(ledger):
    with Session(ledger) as session:
        child = _child(extra_data={"allergy": ["卵"], "medical_notes": "旧記録"})
        session.add(child)
        session.flush()
        session.add(ChildAllergy(child_id=child.id, allergen_name="卵", is_active=False, updated_by="解除担当"))
        session.commit()
    for _ in range(2):
        database.bootstrap_health_records()
    with Session(ledger) as session:
        allergy = session.exec(select(ChildAllergy)).one()
        assert not allergy.is_active and allergy.updated_by == "解除担当"
        profile = session.exec(select(ChildHealthProfile)).one()
        assert profile.medical_history == "旧記録" and not profile.has_allergy


def test_existing_profile_only_imports_missing_allergy_rows(ledger):
    with Session(ledger) as session:
        child = _child(extra_data={"allergy": "卵、乳、魚"})
        session.add(child)
        session.flush()
        profile = ChildHealthProfile(child_id=child.id, has_allergy=False, updated_by="訂正担当")
        session.add_all([
            profile,
            ChildAllergy(child_id=child.id, allergen_name="乳", severity="severe", updated_by="記録担当"),
            ChildAllergy(child_id=child.id, allergen_name="魚", is_active=False, updated_by="解除担当"),
        ])
        session.commit()
        session.refresh(profile)
        original = profile.model_dump()
    for _ in range(2):
        database.bootstrap_health_records()
        with Session(ledger) as session:
            assert session.exec(select(ChildHealthProfile)).one().model_dump() == original
            assert session.exec(select(ChildAllergy.allergen_name, ChildAllergy.is_active,
                                       ChildAllergy.updated_by).order_by(ChildAllergy.id)).all() == [
                ("乳", True, "記録担当"), ("魚", False, "解除担当"), ("卵", True, None),
            ]
            assert child_data_from_child(session.exec(select(Child)).one())["allergy"] == "卵,乳,魚"


def test_approved_child_changes_only_sync_edited_medical_notes(ledger):
    with Session(ledger) as session:
        child = _child(extra_data={"medical_notes": "旧記録", "other": "保持する項目"})
        session.add(child)
        session.flush()
        session.add(ChildHealthProfile(child_id=child.id, medical_history="現行の既往歴", updated_by="記録担当"))
        session.commit()
        for fields, expected in [
            ({"first_name": "一朗"}, "現行の既往歴"),
            ({"medical_notes": "訂正済み"}, "訂正済み"),
            ({"medical_notes": ""}, None),
        ]:
            data = child_data_from_child(child)
            data.pop("medical_notes")
            apply_child_profile_payload(session, child, {"child_data": {**data, **fields}})
            session.commit()
            assert session.exec(select(ChildHealthProfile.medical_history)).one() == expected
            assert child.extra_data["other"] == "保持する項目"
    database.bootstrap_health_records()
    with Session(ledger) as session:
        assert session.exec(select(ChildHealthProfile.medical_history)).one() is None
