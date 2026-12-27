"""Safety and data-preservation checks, with no SCM/firewall/DNS/mail mutation."""
from contextlib import closing, nullcontext
from datetime import timedelta
import hashlib
import http.client
import os
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from beta_setup.core import Installer, SetupError, make_config
from beta_setup.server import SetupServer
from windows_setup import configuration, migration, model, operations, platform, preflight, storage
from windows_setup.manager import ServerManager

INSTANCE = 'e' * 32
RELEASE = {'archive_sha256': 'a' * 64, 'release_tag': 'v2026.9.23.5'}


def values():
    return dict(facility='架空園', adapter='8', ip='192.168.50.20', subnet='192.168.50.0/24',
                ipReserved=True, tls='internal', localHostname='hoikuict.home.arpa', dnsReady=True,
                smtpHost='smtp.example.test', smtpPort='587', smtpUser='user', smtpPassword=' secret ',
                mailFrom='office@example.test', testRecipient='admin@example.test',
                backupPath=r'C:\ExampleBackups', backupTime='02:00', retention='30', noSleep=True,
                dnsToken='fictional-dns', tunnelToken='fictional-tunnel')


class ServerSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_validation_rejects_unsafe_paths_networks_and_mail(self):
        for path in ['C:/', r'\\server\share', r'C:\x\..\y', r'C:\x\CON', r'C:\x\a:stream', 'relative']:
            with self.subTest(path=path), self.assertRaises(SetupError):
                model.local_directory(path)
        for field, value in [('ip', '8.8.8.8'), ('subnet', '0.0.0.0/0'), ('adapter', '8;exit'),
                             ('ip', '192.168.50.255'), ('subnet', '192.168.50.1/24'),
                             ('ipReserved', 'true'), ('backupTime', '25:00'), ('retention', '1')]:
            with self.subTest(field=field), self.assertRaises(SetupError):
                model.normalize_lan({**values(), field: value})
        for address in ['a@example.test,b@example.test', 'a@example.test\nBcc:x@y.test', 'a;b@example.test']:
            with self.assertRaises(SetupError):
                model.email(address)
        result = model.normalize_lan(values())
        self.assertEqual(result['smtpPassword'], ' secret ')
        self.assertEqual(result['dnsToken'], '')

    def test_hostname_and_public_constraints(self):
        for name in ['https://garden.example.org', 'garden.example.org:443', '192.168.1.1', 'a..org', 'a.local']:
            with self.assertRaises(SetupError):
                model.hostname(name)
        lan = {**values(), 'tls': 'domain', 'hostname': 'garden.example.org'}
        with self.assertRaises(SetupError):
            model.normalize_public({'publicHostname': 'other.example.org', 'tunnelToken': 'abc'}, lan)
        self.assertEqual(model.hostname('HOIKUICT.HOME.ARPA', internal=True), 'hoikuict.home.arpa')

    def test_lan_backup_path_includes_instance_and_recovery_drill_directories(self):
        from pathlib import PureWindowsPath

        parent = PureWindowsPath("C:/Backup")
        suffix = (PureWindowsPath("open-hoikuict-" + INSTANCE)
                  / ".open-hoikuict_20261213T134530123456Z_aaaaaaaaaaaa_12345678.partial"
                  / "storage/message_attachments")
        available = 247 - len(str(parent / suffix)) - 1
        accepted = str(parent / ("a" * available))
        with patch.object(model, "reject_links"):
            self.assertEqual(model.local_directory(accepted), accepted)
            for component in ("a" * (available + 1), "a" * (available - 1) + "🌷"):
                with self.assertRaises(SetupError) as error:
                    model.normalize_lan({**values(), "backupPath": str(parent / component)})
                self.assertEqual(error.exception.code, "path_too_long")

    def test_every_changed_connection_value_invalidates_its_proof(self):
        original = values()
        for kind, fields in model.CHECK_FIELDS.items():
            for field in fields:
                with self.subTest(kind=kind, field=field):
                    changed = {**original, field: 'changed'}
                    self.assertNotEqual(model.check_revision(kind, original), model.check_revision(kind, changed))

    def test_drafts_contain_no_passwords_or_confirmation_proofs(self):
        store = storage.DraftStore(self.root)
        store.save('lan', 3, {**values(), 'password': 'private', 'confirm': 'private', 'mailReceived': True})
        result = store.load()
        raw = store.path.read_text()
        for key in ['password', 'confirm', 'smtpPassword', 'dnsToken', 'tunnelToken', 'mailReceived']:
            self.assertNotIn(key, result['values'])
        self.assertNotIn('private', raw)
        self.assertEqual(result['values']['backupTime'], '02:00')

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI')
    def test_secret_storage_is_encrypted_and_rejects_tampering(self):
        path = self.root / 'settings.bin'
        storage.save_secrets(path, {'secret': 'fictional secret value'})
        self.assertNotIn(b'fictional secret value', path.read_bytes())
        self.assertEqual(storage.load_secrets(path)['secret'], 'fictional secret value')
        raw = bytearray(path.read_bytes()); raw[-1] ^= 1; path.write_bytes(raw)
        with self.assertRaises(SetupError):
            storage.load_secrets(path)

    def trial(self):
        trial = self.root / 'trial'
        (trial / 'app/data').mkdir(parents=True)
        (trial / 'app/storage/attachments').mkdir(parents=True)
        make_config(trial / 'app/.env.beta.local', 18001)
        for relative in ['app/hoikuict-beta-auth.db', 'app/data/facility.sqlite']:
            with closing(sqlite3.connect(trial / relative)) as db:
                db.execute('CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)')
                db.execute('INSERT INTO sample(value) VALUES (?)', ('unchanged credential/data',))
                db.commit()
        (trial / 'app/storage/attachments/a.txt').write_text('fictional attachment')
        return trial

    def test_migration_preserves_keys_credentials_attachments_and_source(self):
        source = self.trial()
        before = {p.relative_to(source): hashlib.sha256(p.read_bytes()).hexdigest() for p in source.rglob('*') if p.is_file()}
        target = self.root / 'service'; target.mkdir()
        keys = migration.migrate(source, target)
        self.assertEqual(keys, migration.legacy_keys(source))
        with closing(sqlite3.connect(target / 'data/hoikuict.db')) as db:
            self.assertEqual(db.execute('select value from sample').fetchone()[0], 'unchanged credential/data')
        self.assertEqual((target / 'storage/attachments/a.txt').read_text(), 'fictional attachment')
        self.assertEqual(before, {p.relative_to(source): hashlib.sha256(p.read_bytes()).hexdigest() for p in source.rglob('*') if p.is_file()})
        with self.assertRaises(FileExistsError):
            migration.migrate(source, target)

    def test_migration_does_not_overwrite_database_or_accept_changed_layout(self):
        source = self.trial()
        destination = self.root / 'existing.db'; destination.write_bytes(b'keep')
        with self.assertRaises(SetupError):
            migration.copy_database(source / 'app/hoikuict-beta-auth.db', destination)
        self.assertEqual(destination.read_bytes(), b'keep')
        settings = source / 'app/.env.beta.local'
        settings.write_text(settings.read_text().replace('sqlite:///./hoikuict-beta-auth.db', 'sqlite:///other.db'))
        with self.assertRaises(SetupError):
            migration.legacy_keys(source)

    def test_migration_cancels_trial_mail_before_dispatch_and_keeps_live_mail(self):
        from sqlmodel import Session, create_engine, select
        import database
        from models import ParentAccount, ParentMailDelivery, StaffMailDelivery, User
        from parent_auth import dispatch_pending_parent_mail
        from staff_recovery import dispatch_pending_staff_mail
        from time_utils import utc_now

        source, target = self.trial(), self.root / 'service'
        original = source / 'app/hoikuict-beta-auth.db'
        engine = create_engine('sqlite:///' + original.as_posix())
        self.addCleanup(engine.dispose)
        with patch.object(database, 'engine', engine):
            database.create_db_and_tables()
        with Session(engine) as db:
            parent = ParentAccount(display_name='trial', email='parent@example.test')
            staff = User(display_name='trial', email='staff@example.test')
            db.add_all([parent, staff])
            db.flush()
            for status in ('pending', 'processing', 'sent', 'captured', 'failed'):
                job = dict(status=status, body='http://127.0.0.1/trial', subject='trial',
                           lease_expires_at=utc_now() - timedelta(minutes=1))
                db.add(ParentMailDelivery(parent_account_id=parent.id, message_type='invitation',
                                          recipient=parent.email, **job))
                db.add(StaffMailDelivery(staff_user_id=staff.id, message_type='password_reset_completed',
                                         recipient=staff.email, expires_at=utc_now() + timedelta(hours=1), **job))
            db.commit()
        engine.dispose()
        keys = migration.migrate(source, target)
        env = configuration.production_environment(model.normalize_lan(values()), target, self.root / 'code',
                                                    keys, INSTANCE, 'a'*40, release_manifest=RELEASE)
        self.assertEqual(env['HOIKUICT_PARENT_MAIL_TRANSPORT'], 'smtp')
        baseline = storage.read_json(target / 'data/windows-migration-baseline.json')
        engine = create_engine(env['HOIKUICT_DATABASE_URL'])
        self.addCleanup(engine.dispose)
        with (patch.dict(os.environ, env), Session(engine) as db, closing(sqlite3.connect(original)) as old,
              patch('parent_auth.send_auth_mail') as parent_mail, patch('staff_recovery.send_auth_mail') as staff_mail,
              patch('smtplib.SMTP', side_effect=AssertionError('unexpected SMTP connection'))):
            dispatch_pending_parent_mail(db)
            dispatch_pending_staff_mail(db)
            parent_mail.assert_not_called()
            staff_mail.assert_not_called()
            for delivery in (ParentMailDelivery, StaffMailDelivery):
                table = delivery.__tablename__
                self.assertEqual(baseline['cancelled_trial_mail'][table], 2)
                self.assertEqual(old.execute(f"SELECT count(*) FROM {table} WHERE status IN ('pending','processing')").fetchone()[0], 2)
                jobs = db.exec(select(delivery)).all()
                self.assertCountEqual([job.status for job in jobs], ['cancelled', 'cancelled', 'sent', 'captured', 'failed'])
                for job in jobs:
                    if job.status == 'cancelled':
                        self.assertEqual((job.failure_code, job.body, job.lease_expires_at), ('trial_migration', '', None))
                    else:
                        self.assertEqual(job.body, 'http://127.0.0.1/trial')

    def _worker_scope(self, root, role, scope=None):
        from windows_setup import worker, worker_entry
        env = {'HOIKU_NURSERY_REF': INSTANCE, 'HOIKUICT_GATEWAY_APP_PORT': '20001'}
        if scope:
            env['HOIKU_PLAN_NURSERY_REF'] = scope
        with (patch.object(storage, 'load_secrets', return_value={'environment': env}),
              patch.object(sys, 'argv', ['worker_entry.py', str(root), role]),
              patch.object(sys, 'path', sys.path.copy()), patch.object(os, 'chdir'),
              patch.dict(os.environ, {'HOIKU_PLAN_NURSERY_REF': 'inherited'}),
              patch.object(worker, 'run_service') as service, patch.object(worker, 'run_gateway') as gateway):
            self.assertEqual(worker_entry.main(), 0)
            (service if role == 'service' else gateway).assert_called_once()
            self.assertEqual(os.environ['HOIKU_NURSERY_REF'], INSTANCE)
            if role == 'gateway':
                with patch.object(worker.subprocess, 'Popen') as process:
                    worker.WindowsSupervisor().start('probe')
                    return process.call_args.kwargs['env'].get('HOIKU_PLAN_NURSERY_REF')
            return os.environ.get('HOIKU_PLAN_NURSERY_REF')

    def test_older_launcher_is_prepared_once_and_live_servers_are_never_reclassified(self):
        for live, counts in ((False, True), (False, False), (True, True), (True, False)):
            with self.subTest(live=live, counts=counts):
                target = self.root / f'service-{live}-{counts}'
                data = target / 'data'
                data.mkdir(parents=True)
                journal = target / 'operation.json'
                storage.atomic_json(journal, {'operation': 'lan', 'state': 'complete' if live else 'running'})
                if counts:
                    storage.atomic_json(data / 'windows-migration-baseline.json', {'copy_counts_verified': True})
                with closing(sqlite3.connect(data / 'hoikuict.db')) as db:
                    db.execute("CREATE TABLE parent_mail_deliveries(status TEXT)")
                    db.execute("INSERT INTO parent_mail_deliveries VALUES ('pending')")
                    db.commit()
                    if live:
                        (target / 'ready').touch()
                    scope = None if live else migration.TRIAL_PLAN_NURSERY
                    self.assertEqual(self._worker_scope(target, 'service'), scope)
                    self.assertEqual(self._worker_scope(target, 'gateway'), scope)
                    self.assertEqual(db.execute('SELECT status FROM parent_mail_deliveries').fetchone()[0],
                                     'pending' if live else 'cancelled')
                    storage.atomic_json(journal, {'operation': 'lan', 'state': 'complete'})
                    (target / 'ready').touch()
                    db.execute("INSERT INTO parent_mail_deliveries VALUES ('processing')")
                    db.commit()
                    self.assertEqual(self._worker_scope(target, 'service'), scope)
                    self.assertEqual(self._worker_scope(target, 'gateway'), scope)
                    self.assertEqual(db.execute("SELECT count(*) FROM parent_mail_deliveries WHERE status='processing'").fetchone()[0], 1)

    def test_missing_ready_with_verified_old_copy_never_authorizes_live_mail_cancellation(self):
        data = self.root / 'data'
        data.mkdir()
        baseline = data / 'windows-migration-baseline.json'
        storage.atomic_json(baseline, {'copy_counts_verified': True})
        with closing(sqlite3.connect(data / 'hoikuict.db')) as db:
            db.execute('CREATE TABLE parent_mail_deliveries(status TEXT)')
            db.execute("INSERT INTO parent_mail_deliveries VALUES ('pending')")
            db.commit()
            for operation in (None, {'operation': 'lan', 'state': 'complete'},
                              {'operation': 'public', 'state': 'running'},
                              {'operation': 'lan', 'state': 'rolled_back'}):
                if operation:
                    storage.atomic_json(self.root / 'operation.json', operation)
                with self.subTest(operation=operation), self.assertRaises(SetupError):
                    self._worker_scope(self.root, 'service')
                self.assertEqual(db.execute('SELECT status FROM parent_mail_deliveries').fetchone()[0], 'pending')
                self.assertEqual(storage.read_json(baseline), {'copy_counts_verified': True})

    def test_ready_service_prefers_protected_settings_even_if_baseline_is_broken(self):
        (self.root / 'ready').touch()
        baseline = self.root / 'data/windows-migration-baseline.json'
        baseline.parent.mkdir()
        for raw in ('{', '{"cancelled_trial_mail": {}}',
                    '{"cancelled_trial_mail": {}, "plan_nursery_ref": "stale"}'):
            with self.subTest(raw=raw):
                baseline.write_text(raw, encoding='utf-8')
                self.assertEqual(self._worker_scope(self.root, 'service', 'configured'), 'configured')
                self.assertEqual(self._worker_scope(self.root, 'gateway', 'configured'), 'configured')
                self.assertEqual(baseline.read_text(encoding='utf-8'), raw)

    def test_unknown_service_state_cannot_cancel_messages_and_failed_migration_is_atomic(self):
        data = self.root / 'data'
        data.mkdir()
        with closing(sqlite3.connect(data / 'hoikuict.db')) as db:
            db.execute('CREATE TABLE parent_mail_deliveries(status TEXT)')
            db.execute("INSERT INTO parent_mail_deliveries VALUES ('pending')")
            db.execute('CREATE TABLE staff_mail_deliveries(unrecognized TEXT)')
            db.commit()
            for state in ('complete', 'running'):
                storage.atomic_json(self.root / 'operation.json', {'operation': 'lan', 'state': state})
                with self.assertRaises(SetupError):
                    migration.prepare_trial_for_service(self.root)
                self.assertEqual(db.execute('SELECT status FROM parent_mail_deliveries').fetchone()[0], 'pending')
                self.assertFalse((data / 'windows-migration-baseline.json').exists())

    def test_configured_trial_nursery_is_preserved_without_using_it_as_backup_identity(self):
        source, target = self.trial(), self.root / 'service'
        with (source / 'app/.env.beta.local').open('a', encoding='utf-8') as stream:
            stream.write("HOIKU_NURSERY_REF=test-trial\n")
        keys = migration.migrate(source, target)
        env = configuration.production_environment(model.normalize_lan(values()), target, self.root / 'code',
                                                    keys, INSTANCE, 'a'*40, release_manifest=RELEASE)
        self.assertEqual(env['HOIKU_NURSERY_REF'], INSTANCE)
        self.assertEqual(env['HOIKU_PLAN_NURSERY_REF'], 'test-trial')
        self.assertEqual(migration.prepare_trial_for_service(target), 'test-trial')

    def test_trial_plans_and_facility_examples_remain_visible_after_lan_and_public_changes(self):
        import database
        from sqlmodel import Session, create_engine
        from plan_docs.auth_adapter import _nursery_ref, DEFAULT_NURSERY_REF
        from plan_docs.contracts import DocumentStatus, DocumentType
        from plan_docs.models import PlanDocument
        from plan_docs.services.bunrei import add_facility_example, selected_examples
        from plan_docs.store import SqlModelDocumentRepository

        source, target = self.trial(), self.root / 'service'
        shared = self.root / 'shared.sqlite'
        with closing(sqlite3.connect(shared)) as db:
            db.execute('CREATE TABLE bunrei (id, plan_type, age_class, time_unit, month, item, ryoiki, '
                       'direction, juu_no_sugata, text, needs_review)')
        engine = create_engine('sqlite:///' + (source / 'app/hoikuict-beta-auth.db').as_posix())
        self.addCleanup(engine.dispose)
        with patch.object(database, 'engine', engine):
            database.create_db_and_tables()
        with Session(engine) as db:
            repo = SqlModelDocumentRepository(db)
            plan = repo.create(PlanDocument(0, DocumentType.DAILY_PLAN, '日案', DocumentStatus.DRAFT,
                                            DEFAULT_NURSERY_REF, 'A', 'staff:trial', 'trial', [],
                                            target_date='2026-12-01'))
            before = repo.revisions(plan.id)[0].content_hash
        engine.dispose()
        with patch.dict(os.environ, {'HOIKU_FACILITY_BUNREI_DB_PATH': str(source / 'app/data/facility.sqlite')}):
            example = add_facility_example(nursery_ref=DEFAULT_NURSERY_REF, plan_type='monthly', age_class='1',
                                           item='test', text='架空の園文例')
        keys = migration.migrate(source, target)
        lan = model.normalize_lan(values())
        env = configuration.production_environment(lan, target, self.root / 'code', keys, INSTANCE, 'a'*40,
                                                    release_manifest=RELEASE)
        public = configuration.production_environment(lan, target, self.root / 'code', env, INSTANCE, 'a'*40,
                                                       {'publicHostname': 'garden.example.test'})
        engine = create_engine(env['HOIKUICT_DATABASE_URL'])
        self.addCleanup(engine.dispose)
        for settings in (env, public):
            self.assertEqual(settings['HOIKU_NURSERY_REF'], INSTANCE)
            with (patch.dict(os.environ, {**settings, 'HOIKU_BUNREI_DB_PATH': str(shared)}),
                  patch.object(database, 'engine', engine), Session(engine) as db):
                database.create_db_and_tables()
                repo = SqlModelDocumentRepository(db)
                self.assertEqual([doc.id for doc in repo.list(nursery_ref=_nursery_ref())], [plan.id])
                self.assertEqual(repo.revisions(plan.id)[0].content_hash, before)
                examples = selected_examples({'section': [example.id]}, nursery_ref=_nursery_ref())
                self.assertEqual([item.id for item in examples['section']], [example.id])
        # Older live services already store all plans under their instance ID.
        del env['HOIKU_PLAN_NURSERY_REF']
        changed = configuration.production_environment(lan, target, self.root / 'code', env, INSTANCE, 'a'*40, suspended=True)
        self.assertNotIn('HOIKU_PLAN_NURSERY_REF', changed)
        self.assertEqual(changed['HOIKU_NURSERY_REF'], INSTANCE)

    def test_production_environment_preserves_authentication_and_enforces_security(self):
        from security_config import validate_runtime_security
        source = self.trial()
        code = self.root / 'code'; (code / 'app/assets').mkdir(parents=True)
        (code / 'app/assets/password-blocklist.txt').write_text('password\n')
        keys = migration.legacy_keys(source)
        env = configuration.production_environment(model.normalize_lan(values()), self.root, code, keys, INSTANCE, 'a'*40, release_manifest=RELEASE)
        with patch.dict(os.environ, env, clear=True):
            validate_runtime_security()
        self.assertEqual(env['HOIKUICT_SECRET_KEY'], keys['HOIKUICT_SECRET_KEY'])
        self.assertEqual(env['HOIKUICT_COOKIE_SECURE'], '1')
        self.assertEqual(env['HOIKUICT_CSRF_ENFORCE'], '1')
        self.assertEqual(env['FORWARDED_ALLOW_IPS'], '127.0.0.1')
        self.assertEqual(env['HOIKUICT_ENABLE_MOCK_AUTH'], '0')
        stopped = configuration.production_environment(model.normalize_lan(values()), self.root, code, env, INSTANCE, 'a'*40, suspended=True)
        self.assertEqual(stopped['HOIKUICT_ACTION_MAIL_SUSPENDED'], '1')
        self.assertEqual(stopped['HOIKUICT_PARENT_MAIL_TRANSPORT'], 'smtp')

    def test_service_and_https_are_scoped_and_do_not_embed_secrets(self):
        lan = model.normalize_lan(values())
        conf = configuration.caddy_config(lan, self.root, INSTANCE)
        self.assertFalse(conf['apps']['pki']['certificate_authorities']['local']['install_trust'])
        self.assertEqual(conf['apps']['http']['servers']['lan']['listen'], ['192.168.50.20:443'])
        self.assertTrue(conf['apps']['http']['servers']['tunnel']['listen'][0].startswith('127.0.0.1:'))
        servers = conf['apps']['http']['servers']
        self.assertNotIn('trusted_proxies', servers['lan'])
        self.assertEqual(servers['tunnel']['trusted_proxies'],
                         {'source': 'static', 'ranges': ['127.0.0.1/32']})
        self.assertEqual(servers['tunnel']['client_ip_headers'], ['CF-Connecting-IP'])
        for server in servers.values():
            upstream = server['routes'][0]['handle'][1]
            self.assertEqual(upstream['headers']['request']['set']['X-Forwarded-For'],
                             ['{http.vars.client_ip}'])
        self.assertTrue(conf['admin']['disabled'])
        markup = configuration.service_xml(self.root / 'code', self.root / 'data', INSTANCE)
        self.assertIn('Automatic', markup)
        self.assertNotIn('secret', markup)
        self.assertNotIn('powershell', markup)
        self.assertIn('<startarguments>', markup)
        self.assertNotIn('<arguments>', markup)
        with self.assertRaises(ValueError):
            configuration.service_name('../arbitrary')

    def test_acl_replaces_prior_explicit_grants(self):
        with patch.object(platform, 'powershell') as ps:
            platform.restrict_directory(self.root, owner_sid='S-1-5-21-1234')
        script, data = ps.call_args.args
        self.assertIn('RemoveAccessRuleSpecific', script)
        self.assertIn('SetAccessRuleProtection($true,$false)', script)
        self.assertEqual(len(data['entries']), 3)

    def test_package_tampering_is_detected_before_service_commands(self):
        payload = self.root / 'payload.zip'; payload.write_bytes(b'changed')
        with patch.object(platform, 'restrict_directory'), patch.object(platform, 'run') as run:
            with self.assertRaises(SetupError):
                operations.extract_verified_payload(payload, self.root / 'code', {'archive_sha256': '0'*64})
            run.assert_not_called()

    def test_virtual_service_account_uses_no_password_parameter(self):
        with patch.object(platform, 'service_state', return_value={'exists': False}), \
                patch.object(platform, 'restrict_directory'), patch.object(platform, 'run') as run, \
                patch.dict(os.environ, {'SystemRoot': str(self.root / 'Windows')}):
            platform.install_service(self.root / 'code', self.root / 'data', INSTANCE)
        config = next(call.args[0] for call in run.call_args_list if 'config' in call.args[0])
        self.assertEqual(config[config.index('obj=') + 1], 'NT SERVICE\\' + configuration.service_name(INSTANCE))
        self.assertNotIn('password=', config)

    def test_stop_pending_waits_before_returning_without_second_stop(self):
        code = self.root / 'code'
        state = dict(exists=True, state='Stop Pending', path=str(code / 'service.exe'))
        with patch.object(platform, 'service_state', return_value=state), \
                patch.object(platform, 'powershell') as ps, patch.object(platform, 'run') as run:
            platform.change_service(code, INSTANCE, 'stop')
        run.assert_not_called()
        self.assertEqual(ps.call_args.args[1]['status'], 'Stopped')

    def test_request_hash_and_expiration_precede_mutations(self):
        request_file = self.root / '.server-setup/jobs' / ('f'*32) / 'request.bin'
        request_file.parent.mkdir(parents=True); request_file.write_bytes(b'opaque')
        with patch.object(platform, 'is_admin', return_value=True), patch.object(platform, 'run') as run:
            with self.assertRaises(SetupError) as caught:
                operations.execute_job(request_file, '0'*64)
            self.assertEqual(caught.exception.code, 'request_changed')
            with patch.object(operations, 'load_secrets', return_value={'source': str(self.root), 'operation': 'lan', 'created_at': 0}):
                with self.assertRaises(SetupError) as caught:
                    operations.execute_job(request_file, hashlib.sha256(b'opaque').hexdigest())
            self.assertEqual(caught.exception.code, 'request_expired')
            run.assert_not_called()

    def test_precommit_failure_restores_trial_but_retains_copied_data(self):
        source = self.trial(); data = self.root / 'service'; data.mkdir()
        storage.atomic_json(source / 'installation.json', {'server': {'instance': INSTANCE}})
        (source / 'app/.env.beta.local').rename(source / 'app/.env.beta.migrated')
        (data / 'keep.db').write_bytes(b'preserve')
        with patch.object(platform, 'instance_paths', return_value=(self.root / 'code', data)):
            operation = operations.Operation({'instance': INSTANCE, 'source': str(source), 'operation': 'lan'}, self.root / 'job')
        operation.journal['steps'] = ['retired_trial']
        self.assertTrue(operation.rollback())
        self.assertTrue((source / 'app/.env.beta.local').is_file())
        self.assertNotIn('server', storage.read_json(source / 'installation.json'))
        self.assertEqual((data / 'keep.db').read_bytes(), b'preserve')

    def test_rollback_failure_is_reported_as_blocked(self):
        data = self.root / 'service'; data.mkdir()
        with patch.object(platform, 'instance_paths', return_value=(self.root / 'code', data)):
            operation = operations.Operation({'instance': INSTANCE, 'source': str(self.root), 'operation': 'lan'}, self.root / 'job')
        operation.journal['steps'] = ['installing_service']
        with patch.object(platform, 'change_service', side_effect=RuntimeError('failure')):
            self.assertFalse(operation.rollback())
        self.assertEqual(operation.journal['state'], 'blocked')

    def test_resume_interrupted_operation_prevents_duplicate_setup(self):
        installer = Installer(self.root / 'bundle', self.root / 'trial')
        job = installer.home / '.server-setup/jobs' / ('f'*32)
        storage.atomic_json(job / 'status.json', {'state': 'running'})
        storage.atomic_json(job.parent.parent / 'active-job.json', {'id': job.name, 'operation': 'lan', 'created_at': 0})
        manager = ServerManager(installer)
        with patch.object(manager, 'state', return_value=None):
            self.assertEqual(manager.status()['job']['state'], 'blocked')
            with self.assertRaises(SetupError) as caught:
                manager.begin('lan', values())
        self.assertEqual(caught.exception.code, 'recovery_required')
        installer.close()

    def test_changed_check_cannot_apply_or_elevate(self):
        installer = Installer(self.root / 'bundle', self.root / 'trial', launcher=self.root / 'installer.exe')
        manager = ServerManager(installer)
        with patch.object(manager, 'status', return_value={}), patch.object(platform, 'elevate') as elevate, \
                patch('windows_setup.manager.os', SimpleNamespace(name='nt')):
            with self.assertRaises(SetupError) as caught:
                manager.begin('lan', {**values(), 'mailReceived': True})
            self.assertEqual(caught.exception.code, 'check_expired')
            elevate.assert_not_called()
        installer.close()

    def test_new_http_routes_require_token_host_origin_and_bounded_body(self):
        installer = Installer(self.root / 'bundle', self.root / 'new')
        server = SetupServer(installer)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        def call(path, body=b'{}', headers=None):
            connection = http.client.HTTPConnection('127.0.0.1', server.server_port)
            connection.request('POST', path, body, headers=headers or {})
            response = connection.getresponse(); response.read(); status = response.status; connection.close(); return status
        headers = {'Authorization': 'Bearer '+server.token, 'Origin': server.origin, 'Content-Type': 'application/json'}
        try:
            for route in ('check','draft','apply','cancel','drill','confirm'):
                self.assertEqual(call('/api/server/'+route), 403)
                self.assertEqual(call('/api/server/'+route, headers={**headers, 'Origin':'https://foreign.example'}), 403)
            self.assertEqual(call('/api/server/apply', b'x'*20000, headers), 400)
            self.assertEqual(call('/api/server/apply', headers={**headers, 'Host':'foreign.example'}), 403)
        finally:
            server.shutdown(); server.server_close(); thread.join(); installer.close()

    def test_restart_ignores_healthy_heartbeats_from_previous_process(self):
        from windows_setup.worker import Service
        service = Service(self.root, {'instance': INSTANCE})
        child = MagicMock(); child.poll.return_value = None
        service.children = {'gateway': child}
        with patch('restore_control.service_state', return_value={'online': True, 'healthy': True, 'seen': service.started-1}):
            status = service.status()
            self.assertFalse(status['gateway'] or status['backup'] or status['restore'])

    def test_pending_links_follow_public_origin_and_roll_back_without_touching_sent_mail(self):
        from windows_setup.mail_links import update_pending_links
        (self.root / 'data').mkdir()
        path = self.root / 'data/hoikuict.db'
        with closing(sqlite3.connect(path)) as db, db:
            for table in ('parent_mail_deliveries', 'staff_mail_deliveries'):
                db.execute(f'CREATE TABLE {table} (id INTEGER, body TEXT, status TEXT, message_type TEXT)')
                db.executemany(f'INSERT INTO {table} VALUES (?,?,?,?)', [
                    (1, 'https://hoikuict.home.arpa/activate#code', 'pending', 'parent_activate'),
                    (2, 'https://hoikuict.home.arpa/old', 'sent', 'parent_activate'),
                    (3, 'https://hoikuict.home.arpa.evil.test/a', 'pending', 'parent_activate')])
            db.execute("INSERT INTO parent_mail_deliveries VALUES (4, ?, 'pending','attendance_confirmation')", ('https://hoikuict.home.arpa/attendance',))
        settings = {'root': str(self.root), 'mail_origins': ['https://hoikuict.home.arpa','https://garden.example.org'],
                    'environment': {'HOIKUICT_PARENT_REGISTRATION_BASE_URL': 'https://garden.example.org'}}
        self.assertEqual(update_pending_links(settings), 2)
        with closing(sqlite3.connect(path)) as db:
            records = dict(db.execute('select id,body from parent_mail_deliveries'))
        self.assertEqual(records[1], 'https://garden.example.org/activate#code')
        self.assertEqual(records[2], 'https://hoikuict.home.arpa/old')
        self.assertEqual(records[3], 'https://hoikuict.home.arpa.evil.test/a')
        self.assertEqual(records[4], 'https://hoikuict.home.arpa/attendance')
        settings['environment']['HOIKUICT_PARENT_REGISTRATION_BASE_URL'] = 'https://hoikuict.home.arpa'
        self.assertEqual(update_pending_links(settings), 2)

    def test_retention_preserves_latest_two_foreign_and_incomplete_sets(self):
        from windows_setup.retention import prune_backups
        root = self.root / ('open-hoikuict-'+INSTANCE); root.mkdir()
        names = ['open-hoikuict_2026010'+str(i)+'T000000Z_'+('a'*12) for i in range(1,5)]
        for index,name in enumerate(names):
            storage.atomic_json(root/name/'manifest.json', {'facility_ref': 'other' if index==0 else INSTANCE})
            (root/name/'keep').write_text('fictional backup')
        (root/'.incomplete.partial').mkdir()
        settings = {'instance': INSTANCE, 'lan': {'backupPath': str(root), 'retention': '30'}}
        with patch('restore_control.exclusive_lock', return_value=nullcontext()), patch('restore_control.active_job', return_value=None), patch('restore_control.maintenance', return_value=None), patch('scripts.backup_runtime.verify_backup_set'):
            removed = prune_backups(settings, now=1780000000)
        self.assertEqual(removed, [names[1]])
        self.assertTrue((root/names[0]).exists())
        self.assertTrue((root/names[2]).exists() and (root/names[3]).exists())
        self.assertTrue((root/'.incomplete.partial').exists())

    def test_v2_retention_keeps_monthly_and_pre_restore_backups(self):
        from windows_setup.retention import prune_backups
        root = self.root / ('open-hoikuict-'+INSTANCE); root.mkdir()
        names = [f'open-hoikuict_2026010{i}T000000000001Z_' + 'a'*12 + '_12345678' for i in range(1, 6)]
        for name, retention in zip(names, ['monthly', 'change', 'daily', 'daily', 'daily']):
            storage.atomic_json(root/name/'manifest.json', {'facility_ref': INSTANCE, 'format_version': 2,
                                                           'retention_class': retention})
        settings = {'instance': INSTANCE, 'lan': {'backupPath': str(root), 'retention': '30'}}
        with patch('restore_control.exclusive_lock', return_value=nullcontext()), patch('restore_control.active_job', return_value=None), patch('restore_control.maintenance', return_value=None), patch('scripts.backup_runtime.verify_backup_set'):
            removed = prune_backups(settings, now=1780000000)
        self.assertEqual(removed, [names[2]])
        self.assertTrue(all((root/name).exists() for name in [names[0], names[1], names[3], names[4]]))


class GuidedSetupTests(unittest.TestCase):
    def gmail(self):
        return {**values(), 'mailProvider': 'gmail', 'smtpHost': 'smtp.gmail.com',
                'smtpUser': 'office@example.test', 'smtpPassword': 'abcd efgh ijkl mnop'}

    def test_gmail_presets_and_password_normalization(self):
        result = model.normalize_mail(self.gmail())
        self.assertEqual(result['smtpPassword'], 'abcdefghijklmnop')
        self.assertEqual(result['mailProvider'], 'gmail')
        self.assertEqual(model.normalize_mail(values())['smtpPassword'], ' secret ')
        for key, value in [('smtpHost', 'smtp.other.test'), ('smtpPort', '465'),
                           ('smtpUser', 'different@example.test'), ('smtpPassword', 'short'),
                           ('mailProvider', 'unknown')]:
            with self.subTest(key=key), self.assertRaises(SetupError):
                model.normalize_mail({**self.gmail(), key: value})

    def test_mail_sends_only_one_explicit_recipient_over_starttls(self):
        with patch.object(preflight.smtplib, 'SMTP') as factory:
            smtp = factory.return_value.__enter__.return_value
            preflight.check_mail(self.gmail())
            factory.assert_called_once_with('smtp.gmail.com', 587, timeout=20)
            smtp.starttls.assert_called_once()
            smtp.login.assert_called_once_with('office@example.test', 'abcdefghijklmnop')
            smtp.send_message.assert_called_once()
            message = smtp.send_message.call_args.args[0]
            self.assertEqual(message['To'], 'admin@example.test')
            self.assertIsNone(message['Cc'])
            self.assertIsNone(message['Bcc'])
            self.assertEqual([c[0] for c in smtp.method_calls], ['starttls', 'login', 'send_message'])

    def test_mail_errors_distinguish_auth_connection_and_recipient_without_leaking(self):
        cases = [(preflight.smtplib.SMTPAuthenticationError(535, b'private server response'), 'smtp_auth_failed'),
                 (OSError('private connection detail'), 'smtp_connection_failed'),
                 (preflight.smtplib.SMTPDataError(452, b'private quota response'), 'smtp_failed'),
                 (preflight.smtplib.SMTPRecipientsRefused({'secret@example.test': (550, b'private')}), 'smtp_recipient_failed')]
        for error, code in cases:
            with self.subTest(code=code), patch.object(preflight.smtplib, 'SMTP', side_effect=error):
                with self.assertRaises(SetupError) as caught:
                    preflight.check_mail(self.gmail())
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn('private', str(caught.exception))
                self.assertNotIn('secret@example.test', str(caught.exception))

    def test_connection_reports_independent_results_and_retains_no_false_proof(self):
        adapter = {'id': '8', 'ip': '192.168.50.20', 'private': True}
        fixture = {**values(), 'trustPlan': True}
        manager = ServerManager(MagicMock())
        with patch.object(platform, 'network_adapters', return_value=[adapter]), patch.object(platform, 'dns_answers', return_value=[{'A': ['192.168.50.20'], 'AAAA': [], 'errors': []}]):
            self.assertTrue(manager.check('connection', fixture)['complete'])
            self.assertIn('dns', manager.checks)
            with patch.object(platform, 'dns_answers', side_effect=OSError):
                report = manager.check('connection', fixture)
            self.assertFalse(report['complete'])
            self.assertTrue(report['results']['ip']['passed'])
            self.assertTrue(report['results']['tls']['passed'])
            self.assertEqual(report['results']['dns']['code'], 'dns_unresolved')
            self.assertNotIn('dns', manager.checks)

    def test_domain_check_only_verifies_token_and_zone_without_writing_dns(self):
        fixture = {**values(), 'tls': 'domain', 'hostname': 'hoikuict.garden.org'}
        replies = [{'result': {'status': 'active'}}, {'result': []}, {'result': [{'name': 'garden.org'}]}]
        with patch.object(preflight, 'cloudflare', side_effect=replies) as api:
            preflight.check_certificate_preparation(fixture)
            paths = [call.args[0] for call in api.call_args_list]
            self.assertEqual(paths[0], 'user/tokens/verify')
            self.assertTrue(all(path.startswith('zones?') for path in paths[1:]))

    def test_failed_retest_invalidates_previous_mail_acceptance(self):
        manager = ServerManager(MagicMock())
        with patch.object(preflight, 'check_mail', return_value={'message': 'accepted'}):
            manager.check('mail', self.gmail())
        self.assertIn('mail', manager.checks)
        with patch.object(preflight, 'check_mail', side_effect=SetupError('failed', 'smtp_failed')):
            with self.assertRaises(SetupError):
                manager.check('mail', self.gmail())
        self.assertNotIn('mail', manager.checks)

    def test_guide_draft_resumes_substeps_without_secrets_or_connection_proofs(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = storage.DraftStore(Path(temporary))
            draft = {**self.gmail(), 'mailReceived': True, 'checks': {'mail': True},
                     'mailDrafts': {'gmail': {'smtpPassword': 'never-persist'}},
                     'password': 'never-persist', 'googleReady': True}
            position = {'netStep': 7, 'tokenStep': 2, 'mailStep': 3}
            store.save('lan', 2, draft, {**position, 'secret': 'never-persist'})
            loaded = store.load()
            self.assertEqual(loaded['guide'], position)
            self.assertTrue(loaded['values']['googleReady'])
            for name in ('smtpPassword', 'dnsToken', 'tunnelToken', 'mailReceived', 'mailDrafts', 'checks', 'password'):
                self.assertNotIn(name, loaded['values'])
            self.assertNotIn('never-persist', store.path.read_text())
            for guide in ({'netStep': 8}, {'mailStep': -1}, {'tokenStep': True}, 'invalid'):
                with self.assertRaises(SetupError):
                    store.save('lan', 2, draft, guide)
            storage.atomic_json(store.path, {'format': 1, 'flow': 'lan', 'step': 1, 'values': {'hostname': 'garden.org'}})
            self.assertEqual(store.load()['guide'], {'netStep': 0, 'tokenStep': 0, 'mailStep': 0})

    def test_installer_serves_guided_assets_with_script_restrictions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            installer = Installer(root / 'bundle', root / 'new')
            server = SetupServer(installer)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                for asset in ('/', '/guided.js', '/guide-actions.js', '/guide.css'):
                    connection = http.client.HTTPConnection('127.0.0.1', server.server_port)
                    connection.request('GET', asset)
                    response = connection.getresponse(); body = response.read().decode(); connection.close()
                    self.assertEqual(response.status, 200)
                    self.assertIn("script-src 'self'", response.getheader('Content-Security-Policy'))
                    self.assertNotIn('DEMO-NOT-A-REAL', body)
                    if asset == '/':
                        self.assertIn('guide-actions.js', body)
                        self.assertIn('id="help-dialog"', body)
            finally:
                server.shutdown(); server.server_close(); thread.join(); installer.close()


if __name__ == '__main__':
    unittest.main()
