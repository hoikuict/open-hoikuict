"""In-memory HTTP fixture for capture_billing_guide.cjs. No server or disk database."""
import base64
from datetime import date
import json
import os
from pathlib import Path
import sys

os.environ["HOIKUICT_DATABASE_URL"] = "sqlite://"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.staticfiles import StaticFiles
from sqlmodel import Session, select

from billing_bank_service import verify_setting
from models import (
    BillingClaim, BillingClaimStatus, BillingCycle, BillingCycleStatus, BillingPaymentMethod,
    Child, ChildStatus, DirectDebitStatus, Family, FamilyBillingProfile, User, ZenginExport,
    ZenginExportLine, ZenginExportStatus,
)
from test_billing_bank_setting import BankSettingFormTests
from test_billing_trial import TrialTests
from test_billing_zengin import bank_setting
import zengin_service as z


def populate(test):
    with Session(test.engine) as session:
        session.add(User(id=test.user.user_id, email="demo@example.invalid",
                         display_name=test.user.name, staff_role="admin"))
        cycle = BillingCycle(
            year_month="2027-01", period_start=date(2027, 1, 1), period_end=date(2027, 1, 31),
            withdrawal_date=date(2027, 1, 27), status=BillingCycleStatus.confirmed,
        )
        session.add(cycle)
        session.add(BillingCycle(
            year_month="2027-02", period_start=date(2027, 2, 1), period_end=date(2027, 2, 28),
            withdrawal_date=date(2027, 2, 26), status=BillingCycleStatus.draft,
        ))
        banks = {1: ("若葉銀行", "ﾜｶﾊﾞ", "12", "06"), 2: ("青空銀行", "ｱｵｿﾞﾗ", "27", "20")}
        for i, (title, kana, day, deadline) in banks.items():
            setting = bank_setting()
            setting.collector_code = f"078145097{i}"
            setting.withdrawal_bank_code = f"980{i}"
            setting.withdrawal_bank_name_kana = kana
            setting.contract_config = {
                "title": title, "provider": title, "service": "bank", "target": [f"980{i}"],
                "new_code_policy": "standard" if i == 1 else "zero",
                "format": "zengin", "start": "2026-04", "end": "",
                "schedules": {"2027-01": {"date": f"2027-01-{day}", "deadline": f"2027-01-{deadline}"}},
            }
            verify_setting(setting, "事務管理者")
            session.add(setting)
        session.flush()
        families = [
            ("桜井", "翔", "ｻｸﾗｲ ｼﾖｳ", 3000, 1),
            ("小川", "春", "ｵｶﾞﾜ ﾊﾙ", 1500, 1),
            ("森", "葵", "ﾓﾘ ｱｵｲ", 2000, 2),
        ]
        for i, (surname, name, kana, amount, bank) in enumerate(families, 1):
            family = Family(family_name=surname + "家")
            session.add(family)
            session.flush()
            last, first = kana.split()
            session.add(Child(
                last_name=surname, first_name=name, last_name_kana=last, first_name_kana=first,
                birth_date=date(2023, 4, 1), enrollment_date=date(2024, 4, 1),
                status=ChildStatus.enrolled, family_id=family.id,
            ))
            num = f"042{i:017d}"
            session.add(FamilyBillingProfile(
                family_id=family.id, customer_number=num, direct_debit_status=DirectDebitStatus.active,
                bank_code=f"980{bank}", bank_name_kana=banks[bank][1], branch_code="012",
                branch_name_kana="ﾏﾁ", account_type="1", account_number=f"010291{i}",
                account_holder_kana=kana, new_code="1" if bank == 1 else "0",
                debit_contracts=[{"contract_id": bank, "start": "2026-04", "end": "", "customer_number": num}],
            ))
            session.add(BillingClaim(
                billing_cycle_id=cycle.id, family_id=family.id, total_amount=amount,
                payment_method=BillingPaymentMethod.direct_debit, status=BillingClaimStatus.confirmed,
            ))
        session.commit()


def synthetic_result(test):
    """First movement settled, second failed. Never persisted as a file."""
    with Session(test.engine) as session:
        export = session.exec(select(ZenginExport).where(
            ZenginExport.contract_id == 1, ZenginExport.status == ZenginExportStatus.submitted,
        )).one()
        lines = session.exec(select(ZenginExportLine).where(
            ZenginExportLine.zengin_export_id == export.id,
        ).order_by(ZenginExportLine.id)).all()
        records = [z.build_header_record(export.settings_snapshot, export.withdrawal_date)]
        results = []
        for line, code in zip(lines, ("0", "1"), strict=True):
            record = z.build_data_record(line)
            records.append(record[:111] + code + record[112:])
            results.append(z.ParsedResultRecord(line.customer_number, line.amount, code))
        records.extend([z.build_trailer_record(lines, result_records=results), z.build_end_record()])
        return z.build_file_bytes(records, "cp932", "CRLF")


def run():
    test = BankSettingFormTests()
    test.setUp()
    try:
        test.client.app.mount("/static", StaticFiles(directory="static"))
        if Path("routers/sidebar_preferences.py").is_file():
            from routers import sidebar_preferences
            test.client.app.include_router(sidebar_preferences.router)
        populate(test)
        # A separate in-memory database holds the legacy, untransmitted trial.
        trial = TrialTests()
        trial.setUp()
        test.addCleanup(trial.doCleanups)
        for line in sys.stdin:
            request = json.loads(line)
            if request.get("op") == "result":
                print(json.dumps({"content": base64.b64encode(synthetic_result(test)).decode()}), flush=True)
                continue
            request["content"] = base64.b64decode(request["content"])
            client = trial.client if "/debits/1/trial" in request["url"] else test.client
            client.cookies.clear()
            response = client.request(**request)
            headers = {k: v for k, v in response.headers.items()
                       if k not in ("content-length", "content-encoding")}
            print(json.dumps({
                "status": response.status_code, "headers": headers,
                "content": base64.b64encode(response.content).decode(),
            }), flush=True)
    finally:
        test.doCleanups()


if __name__ == "__main__":
    run()
