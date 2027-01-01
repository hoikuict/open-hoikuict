import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

import auth
from csrf import CsrfTokenMiddleware, generate_csrf_token
from models import StaffSidebarPreference, User
from routers import sidebar_preferences as routes
from sidebar_preferences import MENU_IDS, normalize, save_preference
from template_utils import create_templates
from testing_helpers import authenticate_mock_staff

ENDPOINT='/api/staff/sidebar-preferences'


class SidebarPreferenceTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ, {'HOIKUICT_ENV':'development','HOIKUICT_ENABLE_MOCK_AUTH':'1','HOIKUICT_STAFF_AUTH_MODE':'mock','HOIKUICT_CSRF_ENFORCE':'1'})
        self.env.start();auth.reset_auth_backends()
        self.engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            self.a=User(email='a@example.test',display_name='確認用A',staff_role='can_edit',can_manage_child_records=True)
            self.b=User(email='b@example.test',display_name='確認用B',staff_role='view_only')
            self.admin=User(email='admin@example.test',display_name='確認用管理者',staff_role='admin')
            session.add_all([self.a,self.b,self.admin]);session.commit()
            for user in (self.a,self.b,self.admin):session.refresh(user);session.expunge(user)
        self.app=FastAPI();self.app.add_middleware(CsrfTokenMiddleware);self.app.include_router(routes.router)
        def session_override():
            with Session(self.engine) as session:yield session
        self.app.dependency_overrides[routes.get_session]=session_override
        self.client=TestClient(self.app);self.login(self.a)

    def tearDown(self):
        self.client.close();self.engine.dispose();self.env.stop();auth.reset_auth_backends()

    def login(self,user):
        authenticate_mock_staff(self.client,role=auth.Role(user.staff_role),user_id=user.id,name=user.display_name,can_manage_child_records=user.can_manage_child_records)
        self.token=generate_csrf_token();self.client.cookies.set('hoikuict_csrf',self.token)

    def get(self):return self.client.get(ENDPOINT)

    def payload(self,**values):
        data=self.get().json();return {**{key:data[key] for key in ('user_id','version','order','hidden','custom')},**values}

    def save(self,payload):return self.client.put(ENDPOINT,json=payload,headers={'X-CSRF-Token':self.token})

    def test_get_is_read_only_and_uncached(self):
        response=self.get();self.assertEqual(response.status_code,200);self.assertEqual(response.headers['cache-control'],'no-store')
        self.assertEqual(response.json()['order'],list(MENU_IDS));self.assertFalse(response.json()['custom']);self.assertEqual(response.json()['version'],0)
        with Session(self.engine) as session:self.assertEqual(session.exec(select(StaffSidebarPreference)).all(),[])

    def test_saved_order_visibility_and_account_isolation(self):
        payload=self.payload(custom=True,order=list(reversed(MENU_IDS)),hidden=['plans','manual'])
        self.assertEqual(self.save(payload).status_code,200);self.assertEqual(self.get().json()['hidden'],['plans','manual'])
        self.login(self.b);self.assertEqual(self.get().json()['version'],0);self.assertNotIn('families',self.get().json()['order'])
        self.login(self.a);self.assertEqual(self.get().json()['order'],list(reversed(MENU_IDS)))

    def test_view_only_can_save_own_navigation(self):
        self.login(self.b);response=self.save(self.payload(custom=True,hidden=['plans']))
        self.assertEqual(response.status_code,200);self.assertEqual(response.json()['hidden'],['plans'])

    def test_admin_can_customize_family_link(self):
        self.login(self.admin);self.assertIn('families',self.get().json()['order'])
        self.assertEqual(self.save(self.payload(custom=True,hidden=['families'])).status_code,200)

    def test_stale_version_and_first_save_conflict(self):
        old=self.payload(custom=True,hidden=['health']);self.assertEqual(self.save(old).status_code,200)
        response=self.save({**old,'hidden':['plans']});self.assertEqual(response.status_code,409);self.assertEqual(response.json()['detail']['code'],'conflict')
        self.assertEqual(self.get().json()['hidden'],['health'])
        latest=self.payload(hidden=['manual']);self.assertEqual(self.save(latest).json()['version'],2)
        self.assertEqual(self.save(latest).status_code,409)

    def test_session_switch_cannot_save_under_another_account(self):
        payload=self.payload(custom=True);self.login(self.b)
        response=self.save(payload);self.assertEqual(response.status_code,409);self.assertEqual(response.json()['detail']['code'],'user_changed')
        self.assertEqual(self.get().json()['version'],0)

    def test_inactive_or_missing_staff_cannot_access(self):
        with Session(self.engine) as session:
            user=session.get(User,self.a.id);user.is_active=False;session.add(user);session.commit()
        self.assertEqual(self.get().status_code,401)
        self.client.cookies.clear();self.assertEqual(self.get().status_code,401)

    def test_csrf_is_required(self):
        with patch('csrf.csrf_enforced',return_value=True):
            self.assertEqual(self.client.put(ENDPOINT,json=self.payload()).status_code,403)
            self.assertEqual(self.save(self.payload()).status_code,200)

    def test_invalid_catalog_home_url_duplicates_and_extras_rejected(self):
        valid=self.payload(custom=True)
        for order in [valid['order']+['home'],valid['order']+['https://evil.example'],valid['order'][:-1],valid['order'][:-1]+[valid['order'][0]]]:
            with self.subTest(order=order):self.assertEqual(self.save({**valid,'order':order}).status_code,409)
        for hidden in [['home'],['health','health'],['not-a-menu']]:
            self.assertEqual(self.save({**valid,'hidden':hidden}).status_code,409)
        self.assertEqual(self.save({**valid,'other_user':'x'}).status_code,422)
        self.assertEqual(self.save({**valid,'version':True}).status_code,422)
        self.assertEqual(self.get().json()['version'],0)

    def test_reset_retains_version_and_standard_groups(self):
        self.save(self.payload(custom=True,hidden=list(MENU_IDS)))
        response=self.save(self.payload(custom=False,order=list(reversed(MENU_IDS)),hidden=list(MENU_IDS)))
        self.assertEqual(response.status_code,200);value=response.json()
        self.assertFalse(value['custom']);self.assertEqual(value['hidden'],[]);self.assertEqual(value['order'],list(MENU_IDS));self.assertEqual(value['version'],2)

    def test_new_removed_and_invalid_saved_items_normalize(self):
        result=normalize({'order':['health','retired','health',{}],'hidden':['retired','plans'],'custom':True})
        self.assertEqual(result['order'][0],'health');self.assertEqual(len(result['order']),len(MENU_IDS));self.assertEqual(result['hidden'],['plans'])
        self.assertEqual(normalize(None)['order'],list(MENU_IDS))

    def test_permission_reduction_blocks_stale_save_and_preserves_hidden_preference(self):
        self.save(self.payload(custom=True,hidden=['families']))
        stale=self.payload(custom=True)
        with Session(self.engine) as session:
            user=session.get(User,self.a.id);user.can_manage_child_records=False;session.add(user);session.commit()
        self.assertNotIn('families',self.get().json()['order']);self.assertEqual(self.save(stale).status_code,409)
        self.assertEqual(self.save(self.payload(hidden=['plans'])).status_code,200)
        with Session(self.engine) as session:
            user=session.get(User,self.a.id);user.can_manage_child_records=True;session.add(user);session.commit()
        self.assertIn('families',self.get().json()['hidden'])

    def test_database_failure_does_not_report_success(self):
        with patch.object(routes,'save_preference',side_effect=OperationalError('test',{},Exception('failure'))):
            response=self.save(self.payload(custom=True));self.assertEqual(response.status_code,503)
        self.assertEqual(self.get().json()['version'],0)

    def test_compare_and_swap_rejects_stale_loaded_session(self):
        with Session(self.engine,expire_on_commit=False) as stale:
            # Create, then keep an old ORM row in a different session.
            self.save(self.payload(custom=True))
            old=stale.get(StaffSidebarPreference,self.a.id)
            self.save(self.payload(custom=True,hidden=['plans']))
            from sidebar_preferences import PreferenceConflict
            with self.assertRaises(PreferenceConflict):save_preference(stale,self.a,order=list(MENU_IDS),hidden=['health'],custom=True,version=old.version)
        self.assertEqual(self.get().json()['hidden'],['plans'])

    def test_template_catalog_and_manual_destinations_preserved(self):
        from lxml import html
        templates=create_templates()
        request=Request({'type':'http','method':'GET','scheme':'http','server':('testserver',80),'path':'/plans/','query_string':b'','headers':[]})
        body=templates.env.get_template('base.html').render(request=request,current_user=auth.StaffUser(role=auth.Role.ADMIN,user_id=self.admin.id,name='確認用'),current_parent_user=None)
        tree=html.fromstring(body);ids=tree.xpath('//*[@id="staff-navigation"]//a/@data-menu-id')
        self.assertEqual(ids,['home',*MENU_IDS]);self.assertEqual(len(tree.xpath('//*[@id="sidebar-editor"]')),1)
        for item,route in [('manual','/manual/manual-index/'),('screenshot-manual','/manual-guide-preview/')]:
            a=tree.xpath(f'//a[@data-menu-id="{item}"]')[0];self.assertEqual(a.get('href'),route);self.assertEqual(a.get('target'),'_blank')
        self.assertNotIn('確認用モック',body)


if __name__=='__main__':unittest.main()
