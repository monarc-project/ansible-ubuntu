"""Exercise native maintenance transitions and cleanup without remote hosts."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid

from test_native_configuration import ROOT, command


class MaintenanceTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='monarc-maintenance-', dir='/private/tmp' if Path('/private/tmp').exists() else None)
        self.directory = Path(self.temporary.name)
        self.directory.chmod(0o755)
        self.environment = {**os.environ, 'ANSIBLE_LOCAL_TEMP': str(self.directory / 'tmp'),
                            'ANSIBLE_ROLES_PATH': str(ROOT / 'playbook')}
        self.vhost = self.directory / 'vhost.conf'
        self.original = '<VirtualHost *:80>\n    ServerName monarc.example.test\n    # main configuration\n</VirtualHost>\n'
        self.vhost.write_text(self.original)
        self.active = self.directory / 'conf/monarc.example.test.conf'
        self.log = self.directory / 'events'
        self.fail_once = self.directory / 'fail-configtest'
        self.checker = self.directory / 'apache.py'
        self.checker.write_text('''import pathlib, sys
root = pathlib.Path(__file__).parent
state = (root / 'conf/monarc.example.test.conf').exists()
with (root / 'events').open('a') as log:
    log.write(sys.argv[1] + ':' + str(state) + '\\n')
if sys.argv[1] == 'configtest' and (root / 'fail-configtest').exists():
    (root / 'fail-configtest').unlink()
    sys.exit(1)
''')
        self.values = {'publicHost': 'monarc.example.test', 'ansible_become': False,
            'ansible_python_interpreter': sys.executable, 'ansible_remote_tmp': str(self.directory / 'remote'),
            'monarc_maintenance_vhost_file': str(self.vhost),
            'monarc_maintenance_conf_directory': str(self.active.parent),
            'monarc_maintenance_page_directory': str(self.directory / 'page'),
            'monarc_maintenance_configtest_argv': [sys.executable, str(self.checker), 'configtest'],
            'monarc_maintenance_reload_argv': [sys.executable, str(self.checker), 'reload']}

    def tearDown(self):
        self.temporary.cleanup()

    def run_play(self, path, *args, check=True, inventory='localhost,', values=None):
        return command('ansible-playbook', '-i', str(inventory), str(path),
                       '-e', json.dumps({**self.values, **(values or {})}), *args,
                       env=self.environment, check=check)

    def transition(self, state, check=True):
        path = self.directory / 'transition.json'
        path.write_text(json.dumps([{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
            'tasks': [{'ansible.builtin.include_role': {'name': 'monarc-maintenance'},
                       'vars': {'_monarc_maintenance_state': state}}]}]))
        return self.run_play(path, check=check)

    def test_enable_retry_disable_and_rollback(self):
        self.transition('enabled')
        self.assertTrue(self.active.exists())
        self.assertIn('Scheduled maintenance', (self.directory / 'page/monarc.example.test.html').read_text())
        self.transition('enabled')
        self.assertEqual(1, self.vhost.read_text().count('IncludeOptional'))
        self.assertEqual(2, self.log.read_text().count('reload:True'))
        self.transition('disabled')
        self.assertFalse(self.active.exists())
        before = self.vhost.read_text()
        self.fail_once.touch()
        self.assertNotEqual(0, self.transition('enabled', check=False).returncode)
        self.assertFalse(self.active.exists())
        self.assertEqual(before, self.vhost.read_text())
        self.assertTrue(self.log.read_text().endswith('reload:False\n'))

    def test_first_enable_validation_failure_restores_original_vhost(self):
        self.fail_once.touch()
        self.assertNotEqual(0, self.transition('enabled', check=False).returncode)
        self.assertEqual(self.original, self.vhost.read_text())
        self.assertFalse(self.active.exists())

    def native_fixture(self):
        path = self.directory / 'monarc.yaml'
        for name in ['monarc.yaml', 'monarc-maintenance.yaml', 'deploy.sh']:
            shutil.copyfile(ROOT / 'playbook' / name, self.directory / name)
        probe = self.directory / 'probe.py'
        probe.write_text('''import pathlib, sys
root = pathlib.Path(__file__).parent
active = (root / 'conf/monarc.example.test.conf').exists()
assert active == (sys.argv[3] == 'True'), 'unexpected maintenance state'
(root / (sys.argv[1] + '-' + sys.argv[2])).touch()
if sys.argv[1] == sys.argv[4]:
    sys.exit(27)
''')
        for role in ['monarcfo', 'monarcbo', 'role-apache2', 'role-certbot']:
            tasks = self.directory / 'roles' / role / 'tasks'
            tasks.mkdir(parents=True)
            (tasks / 'main.yml').write_text(json.dumps([{'ansible.builtin.command': {'argv': [
                sys.executable, str(probe), '{{ inventory_hostname }}', role,
                '{{ monarc_maintenance | default(false) | bool }}', '{{ test_fail_host | default("") }}']},
                'notify': role + ' test handler', 'tags': 'stats'}]))
            handlers = tasks.parent / 'handlers'
            handlers.mkdir()
            (handlers / 'main.yml').write_text(json.dumps([{'name': role + ' test handler',
                'ansible.builtin.fail': {'msg': 'Simulated deployment handler failure'},
                'when': 'test_fail_handler | default(false) | bool'}]))
        inventory = self.directory / 'inventory.json'
        inventory.write_text(json.dumps({'all': {'vars': {'ansible_connection': 'local'}, 'children': {
            'dev': {'hosts': {'fo1': {}, 'fo2': {}}}, 'master': {'hosts': {'bo': {}}},
            'rpx': {'hosts': {'rpx': {}}}}}}))
        return path, inventory

    def run_native(self, path, *args, check=True, inventory='localhost,', values=None):
        return command('bash', str(path.with_name('deploy.sh')), '-i', str(inventory),
                       '-e', json.dumps({**self.values, **(values or {})}), *args,
                       env={**self.environment, 'MONARC_ANSIBLE_PLAYBOOK': shutil.which('ansible-playbook')},
                       check=check)

    def test_native_deploy_is_opt_in_and_cleans_up_on_success_and_failure(self):
        path, inventory = self.native_fixture()
        self.run_native(path, inventory=inventory)
        self.assertFalse(self.log.exists(), 'default run must not change maintenance')
        self.run_native(path, inventory=inventory, values={'monarc_maintenance': True})
        self.assertFalse(self.active.exists())
        self.assertIn('reload:True', self.log.read_text())
        result = self.run_native(path, inventory=inventory, values={
            'monarc_maintenance': True, 'test_fail_host': 'fo2'}, check=False)
        self.assertEqual(2, result.returncode)
        self.assertFalse(self.active.exists(), result.stdout + result.stderr)
        self.assertTrue(self.log.read_text().endswith('reload:False\n'))

    def test_handler_failure_also_restores_proxying(self):
        path, inventory = self.native_fixture()
        result = self.run_native(path, inventory=inventory, values={
            'monarc_maintenance': True, 'test_fail_handler': True}, check=False)
        self.assertEqual(2, result.returncode)
        self.assertFalse(self.active.exists(), result.stdout + result.stderr)
        self.assertTrue(self.log.read_text().endswith('reload:False\n'))

    def test_reverse_proxy_failure_also_restores_proxying(self):
        path, inventory = self.native_fixture()
        result = self.run_native(path, inventory=inventory, values={
            'monarc_maintenance': True, 'test_fail_host': 'rpx'}, check=False)
        self.assertEqual(2, result.returncode)
        self.assertFalse(self.active.exists(), result.stdout + result.stderr)
        self.assertTrue(self.log.read_text().endswith('reload:False\n'))

    def test_failed_enable_prevents_deployment_and_still_runs_cleanup(self):
        path, inventory = self.native_fixture()
        self.fail_once.touch()
        result = self.run_native(path, inventory=inventory, values={
            'monarc_maintenance': True}, check=False)
        self.assertEqual(2, result.returncode)
        self.assertFalse(self.active.exists())
        self.assertFalse((self.directory / 'fo1-monarcfo').exists())
        self.assertTrue(self.log.read_text().endswith('reload:False\n'))

    def test_tags_limits_check_mode_and_explicit_recovery(self):
        path, inventory = self.native_fixture()
        result = self.run_native(path, '--limit', 'fo1', inventory=inventory,
                               values={'monarc_maintenance': True}, check=False)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.log.exists())
        self.run_native(path, '--tags', 'fo', '--limit', 'dev:rpx', inventory=inventory,
                      values={'monarc_maintenance': True})
        self.assertFalse(self.active.exists())
        self.assertFalse((self.directory / 'bo-monarcbo').exists())
        (self.directory / 'fo1-monarcfo').unlink()
        self.run_native(path, '--tags', 'stats', '--limit', 'dev:rpx', inventory=inventory,
                      values={'monarc_maintenance': True})
        self.assertTrue((self.directory / 'fo1-monarcfo').exists(), 'nested role tags must still select tasks')
        self.assertFalse(self.active.exists())
        self.log.unlink()
        self.run_native(path, '--check', inventory=inventory, values={'monarc_maintenance': True})
        self.assertFalse(self.log.exists())
        manual = ROOT / 'playbook/monarc-maintenance.yaml'
        self.assertNotEqual(0, self.run_play(manual, inventory=inventory, check=False).returncode)
        self.run_play(manual, inventory=inventory, values={'monarc_maintenance_state': 'enabled'})
        self.assertTrue(self.active.exists())
        self.run_play(manual, inventory=inventory, values={'monarc_maintenance_state': 'disabled'})
        self.assertFalse(self.active.exists())


@unittest.skipUnless(os.environ.get('MONARC_MAINTENANCE_RUNTIME_TEST') == '1',
                     'Set MONARC_MAINTENANCE_RUNTIME_TEST=1 for disposable Apache HTTP checks')
class ApacheMaintenanceTest(MaintenanceTest):
    # Reuse fixtures without repeating the orchestration tests in a container.
    test_enable_retry_disable_and_rollback = None
    test_first_enable_validation_failure_restores_original_vhost = None
    test_native_deploy_is_opt_in_and_cleans_up_on_success_and_failure = None
    test_handler_failure_also_restores_proxying = None
    test_reverse_proxy_failure_also_restores_proxying = None
    test_failed_enable_prevents_deployment_and_still_runs_cleanup = None
    test_tags_limits_check_mode_and_explicit_recovery = None

    def test_http_maintenance_and_return_to_proxying(self):
        name = 'monarc-maintenance-' + uuid.uuid4().hex[:12]
        (self.directory / 'web').mkdir()
        (self.directory / 'web/index.html').write_text('Application available')
        (self.directory / 'web/token').write_text('ACME challenge')
        config = self.directory / 'httpd.conf'
        config.write_text('''ServerRoot /usr/local/apache2
Listen 80
Listen 8081
ServerName localhost
LoadModule mpm_event_module modules/mod_mpm_event.so
LoadModule unixd_module modules/mod_unixd.so
LoadModule authz_core_module modules/mod_authz_core.so
LoadModule alias_module modules/mod_alias.so
LoadModule headers_module modules/mod_headers.so
LoadModule rewrite_module modules/mod_rewrite.so
LoadModule proxy_module modules/mod_proxy.so
LoadModule proxy_http_module modules/mod_proxy_http.so
User www-data
Group www-data
PidFile /tmp/httpd.pid
ErrorLog /proc/self/fd/2
''' + f'''
<Directory "{self.directory}/web">
 Require all granted
</Directory>
<VirtualHost *:8081>
 DocumentRoot "{self.directory}/web"
</VirtualHost>
Include "{self.vhost}"
<VirtualHost *:80>
 ServerName other.example.test
 DocumentRoot "{self.directory}/web"
</VirtualHost>
''')
        self.original = f'''<VirtualHost *:80>
 ServerName monarc.example.test
 # main configuration
 Alias "/.well-known/acme-challenge/" "{self.directory}/web/"
 RewriteEngine On
 RewriteCond %{{HTTP_USER_AGENT}} ^MONARC/
 RewriteRule ^ /dashboard [R,L]
 ProxyPass "/bo/" "http://127.0.0.1:8081/"
 <Location /tenant/>
  ProxyPass "http://127.0.0.1:8081/"
 </Location>
</VirtualHost>
'''
        self.vhost.write_text(self.original)
        self.values['monarc_maintenance_configtest_argv'] = ['docker', 'exec', name, 'httpd', '-t', '-f', str(config)]
        self.values['monarc_maintenance_reload_argv'] = ['docker', 'exec', name, 'httpd', '-k', 'graceful', '-f', str(config)]
        try:
            command('docker', 'run', '-d', '--name', name, '-p', '127.0.0.1::80',
                    '-v', f'{self.directory}:{self.directory}:ro', 'httpd:2.4-bookworm',
                    'httpd', '-DFOREGROUND', '-f', str(config))
            port = json.loads(command('docker', 'inspect', name).stdout)[0]['NetworkSettings']['Ports']['80/tcp'][0]['HostPort']
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def request(path, method='GET', host='monarc.example.test', agent='test'):
                req = urllib.request.Request('http://127.0.0.1:' + port + path,
                    method=method, headers={'Host': host, 'User-Agent': agent})
                try:
                    response = opener.open(req, timeout=5)
                except urllib.error.HTTPError as error:
                    response = error
                with response:
                    return response.status, response.headers, response.read()

            for attempt in range(30):
                try:
                    if request('/bo/index.html')[0] == 200:
                        break
                except OSError:
                    pass
                time.sleep(.2)
            self.assertEqual(200, request('/bo/index.html')[0])
            self.transition('enabled')
            for path in ['/bo/index.html', '/tenant/index.html', '/bo/api/reset']:
                for method in ['GET', 'POST', 'HEAD']:
                    status, headers, body = request(path, method, agent='MONARC/2.14')
                    self.assertEqual(503, status, (path, method, body))
                    self.assertEqual('300', headers['Retry-After'])
                    self.assertIn('no-store', headers['Cache-Control'])
                    if method != 'HEAD':
                        self.assertIn(b'Scheduled maintenance', body)
            self.assertEqual(200, request('/index.html', host='other.example.test')[0])
            self.assertEqual(200, request('/.well-known/acme-challenge/token')[0])
            self.transition('disabled')
            self.assertEqual(200, request('/bo/index.html')[0])
            self.assertEqual(200, request('/tenant/index.html')[0])
        finally:
            command('docker', 'rm', '-f', name, check=False)


if __name__ == '__main__':
    unittest.main(verbosity=2)
