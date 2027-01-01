"""Actual health routes/templates with fictional in-memory data. Loopback only."""
import os
import sys
from pathlib import Path
from datetime import date

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
os.environ.update(PYTHON_DOTENV_DISABLED='1', HOIKUICT_ENV='test', HOIKUICT_DATABASE_URL='sqlite://',
                  HOIKUICT_ENABLE_MOCK_AUTH='1', HOIKUICT_PARENT_MAIL_TRANSPORT='disabled',
                  HOIKUICT_CLASS_KIOSK_PUSH='disabled', HOIKUICT_CLASS_KIOSK_WORKER='0')

from fastapi.staticfiles import StaticFiles
from sqlmodel import Session, select, delete
from models import Child, ChildSex, Family, HealthCheckRecord, HealthCheckCorrection, HealthCheckType
import child_health_service
import growth_reference
from test_child_health import ChildHealthRouterTests
from testing_helpers import authenticate_mock_staff

fixture = ChildHealthRouterTests()
fixture.setUp()
app = fixture.app
app.mount('/static', StaticFiles(directory=ROOT/'static'), name='static')
child_health_service.local_today = lambda: date(2026,12,6)
reference_loader = growth_reference.load_reference


@app.get('/__fixture/auth')
def auth(role: str = 'can_edit'):
    from auth import Role
    authenticate_mock_staff(fixture.client, role=Role(role), name='見本 職員')
    return dict(fixture.client.cookies)


@app.post('/__fixture/reset')
def reset(scenario: str = 'filled', sex: str = 'male', birth: str = '2025-05-15'):
    growth_reference.load_reference = (lambda: None) if scenario == 'error' else reference_loader
    with Session(fixture.engine) as db:
        db.exec(delete(HealthCheckCorrection));db.exec(delete(HealthCheckRecord))
        child=db.get(Child,fixture.child_id)
        child.last_name='見本';child.first_name='あおい';child.extra_data={}
        child.sex=ChildSex(sex);child.birth_date=date.fromisoformat(birth)
        db.get(Family,child.family_id).family_name='見本家'
        db.add(child)
        rows=[('2025-11-15',65.8,7.1),('2025-12-15',67.1,7.5),('2026-04-01',70,8.3),('2026-05-01',70.5,7.9),('2026-06-01',71,8.2),('2026-07-01',72,8.4),('2026-08-01',72.5,8.7),('2026-09-01',73.5,8.9),('2026-10-15',75.8,9.1),('2026-11-15',77.5,9.1)]
        if scenario=='empty':rows=[]
        if scenario=='single':rows=rows[-1:]
        if scenario=='boundary':rows=[('2026-11-13',83.5,11.0),('2026-11-16',83.7,11.1)]
        if scenario=='newborn':rows=[('2026-01-01',49.5,3.0),('2026-01-03',None,2.9),('2026-01-30',53.4,4.0)]
        for i,(day,height,weight) in enumerate(rows):
            if scenario=='partial':weight=None
            db.add(HealthCheckRecord(child_id=child.id,checked_at=date.fromisoformat(day),
                check_type=HealthCheckType.periodic,height_cm=height,weight_kg=weight,
                doctor_name='見本 職員'))
        if scenario=='duplicate':
            db.add(HealthCheckRecord(child_id=child.id,checked_at=date(2026,11,15),check_type=HealthCheckType.entrance,height_cm=77.0))
        db.commit()
    return {'child_id':fixture.child_id,'scenario':scenario}


@app.get('/__fixture/records')
def records():
    with Session(fixture.engine) as db:
        return {'records':[r.model_dump(mode='json') for r in db.exec(select(HealthCheckRecord)).all()],
                'corrections':[r.model_dump(mode='json') for r in db.exec(select(HealthCheckCorrection)).all()]}


reset()
if __name__ == '__main__':
    import uvicorn
    try:
        uvicorn.run(app,host='127.0.0.1',port=8247,log_level='warning')
    finally:
        fixture.tearDown()
