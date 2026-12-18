"""Run with Python 3 and ansible-playbook; opt into Docker runtime tests explicitly."""
import json
import os
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import tempfile
import time
import unittest
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / 'playbook/monarc-ghcr'


def command(*args, env=None, check=True):
    result = subprocess.run(args, env=env, text=True, capture_output=True, timeout=300)
    if check and result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return result


class GhcrDeploymentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Path(tempfile.mkdtemp(prefix='monarc-ghcr-test-', dir='/private/tmp' if Path('/private/tmp').exists() else None))
        cls.environment = {**os.environ, 'ANSIBLE_CONFIG': str(ROOT / 'ghcr/ansible.cfg'),
                           'ANSIBLE_LOCAL_TEMP': str(cls.directory / 'ansible-tmp')}
        cls.values = {
            'monarc_ghcr_project': 'monarc-test-' + secrets.token_hex(4),
            'monarc_ghcr_directory': '/opt/monarc-test',
            'monarc_ghcr_backup_directory': str(cls.directory / 'backups'),
            'monarc_ghcr_manage_apache': False,
            'monarc_ghcr_fo_image': os.environ.get('MONARC_TEST_FO_IMAGE', 'ghcr.io/monarc-project/monarcappfo:local-test'),
            'monarc_ghcr_bo_image': os.environ.get('MONARC_TEST_BO_IMAGE', 'ghcr.io/monarc-project/monarcappbo:local-test'),
            'monarc_ghcr_fo_domain': 'fo.monarc.test',
            'monarc_ghcr_bo_domain': 'bo.monarc.test',
            'monarc_ghcr_db_admin_password': secrets.token_hex(24),
            'monarc_ghcr_bo_db_password': secrets.token_hex(24) + "'$x",
            'monarc_ghcr_fo_db_password': secrets.token_hex(24) + "'$x",
            'monarc_ghcr_bo_admin_password': secrets.token_hex(24),
            'monarc_ghcr_fo_admin_password': secrets.token_hex(24),
            'monarc_ghcr_fo_port': 18581,
            'monarc_ghcr_bo_port': 18582,
            'monarc_ghcr_fo_certificate': '/tmp/test.crt',
            'monarc_ghcr_fo_certificate_key': '/tmp/test.key',
            'monarc_ghcr_bo_certificate': '/tmp/test.crt',
            'monarc_ghcr_bo_certificate_key': '/tmp/test.key',
        }
        cls.values.update(getattr(cls, 'extra_values', {}))
        for name in ['config', 'scripts', 'secrets', 'backups']:
            (cls.directory / name).mkdir()
        for name in ['initialize.php', 'start.sh', 'stats-init.py']:
            shutil.copyfile(ROLE / 'files' / name, cls.directory / 'scripts' / name)
        for name in ['db_admin_password', 'bo_admin_password', 'fo_admin_password']:
            (cls.directory / 'secrets' / name).write_text(cls.values['monarc_ghcr_' + name])
        if cls.values.get('monarc_ghcr_stats_enabled'):
            for name in ['stats_db_password', 'stats_secret_key', 'stats_api_key']:
                (cls.directory / 'secrets' / name).write_text(cls.values['monarc_ghcr_' + name])
        cls.render()

    @classmethod
    def render(cls):
        tasks = []
        for source, target in [('compose.yml.j2', 'compose.yml'),
                               ('bo.local.php.j2', 'config/bo.local.php'),
                               ('fo.local.php.j2', 'config/fo.local.php')]:
            tasks.append({'ansible.builtin.template': {
                'src': str(ROLE / 'templates' / source),
                'dest': str(cls.directory / target), 'mode': '0644'}})
        for office in ['bo', 'fo']:
            tasks.append({'ansible.builtin.template': {
                'src': str(ROLE / 'templates/apache.conf.j2'),
                'dest': str(cls.directory / (office + '.conf')), 'mode': '0644'},
                'vars': {'item': office}})
        if cls.values.get('monarc_ghcr_stats_enabled'):
            tasks.append({'ansible.builtin.template': {
                'src': str(ROLE / 'templates/stats.py.j2'),
                'dest': str(cls.directory / 'config/stats.py'), 'mode': '0600'}})
        tasks.append({'ansible.builtin.include_role': {'name': 'monarc-ghcr', 'tasks_from': 'fingerprint'}})
        play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                 'vars_files': [str(ROLE / 'defaults/main.yml')],
                 'vars': cls.values, 'tasks': tasks}]
        path = cls.directory / 'render.json'
        path.write_text(json.dumps(play))
        values_path = cls.directory / 'values.json'
        values_path.write_text(json.dumps(cls.values))
        return command('ansible-playbook', '-i', 'localhost,', str(path), '-e', '@' + str(values_path), env=cls.environment)

    def compose(self, *args, check=True):
        return command('docker', 'compose', '--project-name', self.values['monarc_ghcr_project'],
                       '--project-directory', str(self.directory), '-f', str(self.directory / 'compose.yml'),
                       *args, check=check)

    def test_rendered_compose_keeps_code_in_images_and_database_private(self):
        data = json.loads(self.compose('--profile', 'initialize', 'config', '--format', 'json').stdout)
        services = data['services']
        self.assertNotIn('ports', services['db'])
        self.assertEqual(['--innodb-buffer-pool-size=512M'], services['db']['command'])
        for office in ['bo', 'fo']:
            service = services[office]
            self.assertEqual('127.0.0.1', service['ports'][0]['host_ip'])
            self.assertFalse(service.get('secrets'))
            self.assertNotIn('DBPASSWORD_ADMIN', service['environment'])
            self.assertEqual('/deployment/start.sh', service['entrypoint'][1])
            mounts = {mount['target']: mount for mount in service['volumes']}
            self.assertEqual('volume', mounts['/var/www/html/monarc/data']['type'])
            self.assertTrue(mounts['/var/www/html/monarc/config/autoload/local.php']['read_only'])
            self.assertNotIn('/var/www/html/monarc', mounts)

    def test_second_render_is_unchanged(self):
        self.assertIn('changed=0', self.render().stdout)

    def test_buffer_pool_override_changes_only_database_and_deployment_fingerprint(self):
        target = self.directory / 'buffer-pool-compose.yml'
        tasks = [
            {'ansible.builtin.include_role': {'name': 'monarc-ghcr', 'tasks_from': 'fingerprint'},
             'vars': {'monarc_ghcr_db_buffer_pool_size': '512M'}},
            {'ansible.builtin.set_fact': {'_default_fingerprint': '{{ _monarc_desired_fingerprint }}'},
             'no_log': True},
            {'ansible.builtin.include_role': {'name': 'monarc-ghcr', 'tasks_from': 'fingerprint'},
             'vars': {'monarc_ghcr_db_buffer_pool_size': '1G'}},
            {'ansible.builtin.assert': {
                'that': '_default_fingerprint != _monarc_desired_fingerprint'}},
            {'ansible.builtin.template': {'src': str(ROLE / 'templates/compose.yml.j2'),
                'dest': str(target), 'mode': '0600'},
             'vars': {'monarc_ghcr_db_buffer_pool_size': '1G'}},
        ]
        play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                 'vars_files': [str(ROLE / 'defaults/main.yml')],
                 'vars': self.values, 'tasks': tasks}]
        path = self.directory / 'buffer-pool-render.json'
        path.write_text(json.dumps(play))
        command('ansible-playbook', '-i', 'localhost,', str(path),
                '-e', json.dumps(self.values), env=self.environment)
        original = json.loads(self.compose('--profile', 'initialize', 'config', '--format', 'json').stdout)
        arguments = ['docker', 'compose', '--project-name', self.values['monarc_ghcr_project'],
                     '--project-directory', str(self.directory), '-f', str(target)]
        if hasattr(self, 'platform'):
            arguments.extend(['-f', str(self.platform)])
        updated = json.loads(command(*arguments, '--profile', 'initialize',
                                     'config', '--format', 'json').stdout)
        self.assertEqual(['--innodb-buffer-pool-size=1G'], updated['services']['db']['command'])
        updated['services']['db']['command'] = original['services']['db']['command']
        self.assertEqual(original, updated)

    def test_php_configuration_and_bootstrap_syntax(self):
        for path in [self.directory / 'config/bo.local.php', self.directory / 'config/fo.local.php',
                     ROLE / 'files/initialize.php']:
            command('php', '-l', str(path))
        command('bash', '-n', str(ROLE / 'files/start.sh'))

    def test_preflight_accepts_pins_and_rejects_unsafe_inputs(self):
        values = {**self.values, 'monarc_ghcr_fo_image': 'ghcr.io/monarc-project/monarcappfo:v2.14.3',
                  'monarc_ghcr_backup_directory': '/opt/monarc-test/backups',
                  'monarc_ghcr_bo_image': 'ghcr.io/monarc-project/monarcappbo@sha256:' + 'a' * 64,
                  'ansible_facts': {'distribution': 'Ubuntu', 'distribution_version': '26.04',
                                    'architecture': 'x86_64'}}
        for overrides, valid in [({}, True), ({'monarc_ghcr_fo_image': 'ghcr.io/monarc-project/monarcappfo:latest'}, False),
                                  ({'monarc_ghcr_db_buffer_pool_size': '1G'}, True),
                                  ({'monarc_ghcr_db_buffer_pool_size': '0M'}, False),
                                  ({'monarc_ghcr_db_buffer_pool_size': '512M --skip-grant-tables'}, False),
                                  ({'monarc_ghcr_db_buffer_pool_size': 512}, False),
                                  ({'monarc_ghcr_common_database': 'bad;DROP DATABASE x'}, False),
                                  ({'monarc_ghcr_fo_admin_password': 'admin'}, False),
                                  ({'monarc_ghcr_db_admin_password': 'a' * 32 + '\n'}, False),
                                  ({'monarc_ghcr_bo_port': 18581}, False)]:
            play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                     'vars_files': [str(ROLE / 'defaults/main.yml')],
                     'vars': {**values, **overrides},
                     'tasks': [{'ansible.builtin.include_role': {'name': 'monarc-ghcr', 'tasks_from': 'validate'}}]}]
            path = self.directory / 'preflight.json'
            path.write_text(json.dumps(play))
            result = command('ansible-playbook', '-i', 'localhost,', str(path), '-e', json.dumps({**values, **overrides}),
                             env=self.environment, check=False)
            self.assertEqual(valid, result.returncode == 0, result.stdout + result.stderr)

    @unittest.skipUnless(os.environ.get('MONARC_GHCR_RUNTIME_TEST') == '1', 'Set MONARC_GHCR_RUNTIME_TEST=1 for Docker tests')
    def test_database_buffer_pool_persists_through_recreation_and_size_changes(self):
        variable = 'monarc_ghcr_db_buffer_pool_size'
        original = self.values.get(variable)

        def sql(statement):
            return self.compose('exec', '-T', 'db', 'sh', '-ec',
                'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; '
                'exec mariadb -uroot --batch --skip-column-names -e "$1"',
                'buffer-pool-test', statement).stdout.strip()

        try:
            self.compose('up', '-d', '--wait', '--wait-timeout', '180', 'db')
            self.assertEqual('536870912', sql('SELECT @@global.innodb_buffer_pool_size'))
            sql('CREATE DATABASE buffer_pool_test; '
                'CREATE TABLE buffer_pool_test.marker (id INT PRIMARY KEY); '
                'INSERT INTO buffer_pool_test.marker VALUES (42)')
            self.compose('up', '-d', '--force-recreate', '--wait', '--wait-timeout', '180', 'db')
            self.assertEqual('536870912', sql('SELECT @@global.innodb_buffer_pool_size'))
            self.assertEqual('42', sql('SELECT id FROM buffer_pool_test.marker'))

            self.values[variable] = '256M'
            self.render()
            self.compose('up', '-d', '--wait', '--wait-timeout', '180', 'db')
            self.assertEqual('268435456', sql('SELECT @@global.innodb_buffer_pool_size'))
            self.assertEqual('42', sql('SELECT id FROM buffer_pool_test.marker'))
        finally:
            self.compose('--profile', 'initialize', 'down', '--volumes', check=False)
            if original is None:
                self.values.pop(variable, None)
            else:
                self.values[variable] = original
            self.render()

    @unittest.skipUnless(os.environ.get('MONARC_GHCR_RUNTIME_TEST') == '1', 'Set MONARC_GHCR_RUNTIME_TEST=1 for Docker tests')
    def test_apache_https_configuration(self):
        import yaml  # Available in the Ansible controller's Python environment.

        command('openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-subj', '/CN=monarc.test', '-keyout', str(self.directory / 'test.key'),
                '-out', str(self.directory / 'test.crt'))
        project = self.values['monarc_ghcr_project']
        sites = self.directory / 'apache-sites'
        sites.mkdir()
        # Start Apache with the package configuration before applying the role.
        startup = '''a2dismod ssl >/dev/null
mkdir -p /tmp/bo /tmp/fo
echo BackOffice > /tmp/bo/index.html
echo FrontOffice > /tmp/fo/index.html
php -S 127.0.0.1:18582 -t /tmp/bo >/tmp/bo.log 2>&1 &
php -S 127.0.0.1:18581 -t /tmp/fo >/tmp/fo.log 2>&1 &
exec apache2-foreground'''
        container = command('docker', 'run', '-d', '--rm', '--entrypoint', 'bash',
                            '-p', '127.0.0.1::80', '-p', '127.0.0.1::443',
                            '-v', str(self.directory) + ':/monarc-test:ro',
                            self.values['monarc_ghcr_bo_image'], '-ec', startup).stdout.strip()
        try:
            for office in ['bo', 'fo']:
                name = project + '-' + office + '.conf'
                command('docker', 'exec', container, 'ln', '-s', '/monarc-test/apache-sites/' + name,
                        '/etc/apache2/sites-available/' + name)
            tasks = yaml.safe_load((ROLE / 'tasks/apache.yml').read_text())
            handlers = yaml.safe_load((ROLE / 'handlers/main.yml').read_text())
            # Run the real notifying tasks and handlers; adapt host paths and
            # systemd's reload to the disposable container's foreground Apache.
            tasks = [task for task in tasks if not any(key in task for key in
                     ['ansible.builtin.apt', 'ansible.builtin.systemd_service'])]
            for task in tasks:
                if 'ansible.builtin.command' in task:
                    task['ansible.builtin.command']['argv'][:0] = ['docker', 'exec', container]
                if 'ansible.builtin.template' in task:
                    template = task['ansible.builtin.template']
                    template['src'] = str(ROLE / 'templates/apache.conf.j2')
                    template['dest'] = str(sites) + '/{{ monarc_ghcr_project }}-{{ item }}.conf'
            for handler in handlers:
                if 'ansible.builtin.command' in handler:
                    handler['ansible.builtin.command'] = {
                        'argv': ['docker', 'exec', container, 'apache2ctl', 'configtest']}
                if 'ansible.builtin.systemd_service' in handler:
                    del handler['ansible.builtin.systemd_service']
                    handler['ansible.builtin.command'] = {
                        'argv': ['docker', 'exec', container, 'apache2ctl', 'graceful']}
            values = {**self.values}
            for office in ['bo', 'fo']:
                values['monarc_ghcr_' + office + '_certificate'] = '/monarc-test/test.crt'
                values['monarc_ghcr_' + office + '_certificate_key'] = '/monarc-test/test.key'
            play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                     'vars': values, 'tasks': tasks, 'handlers': handlers}]
            path = self.directory / 'apache-handlers.json'
            path.write_text(json.dumps(play))

            def apply():
                return command('ansible-playbook', '-i', 'localhost,', str(path),
                               env=self.environment, check=False)

            result = apply()
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertLess(result.stdout.index('RUNNING HANDLER [Check MONARC'),
                            result.stdout.index('RUNNING HANDLER [Reload MONARC'))
            port = command('docker', 'port', container, '443/tcp').stdout.strip().rsplit(':', 1)[1]
            for office, expected in [('bo', 'BackOffice'), ('fo', 'FrontOffice')]:
                request = urllib.request.Request('https://127.0.0.1:' + port + '/',
                    headers={'Host': self.values['monarc_ghcr_' + office + '_domain']})
                with urllib.request.urlopen(request, context=ssl._create_unverified_context()) as response:
                    self.assertEqual(expected, response.read().decode().strip())
            result = apply()
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertNotIn('RUNNING HANDLER', result.stdout)

            # Invalid changes must fail validation without reloading Apache.
            template = self.directory / 'invalid-apache.conf.j2'
            template.write_text((ROLE / 'templates/apache.conf.j2').read_text() + '\nInvalidMonarcDirective on\n')
            for task in tasks:
                if 'ansible.builtin.template' in task:
                    task['ansible.builtin.template']['src'] = str(template)
            path.write_text(json.dumps(play))
            result = apply()
            self.assertNotEqual(0, result.returncode)
            self.assertIn('RUNNING HANDLER [Check MONARC', result.stdout)
            self.assertNotIn('RUNNING HANDLER [Reload MONARC', result.stdout)
        finally:
            command('docker', 'stop', '--time', '5', container, check=False)

    @unittest.skipUnless(os.environ.get('MONARC_GHCR_RUNTIME_TEST') == '1', 'Set MONARC_GHCR_RUNTIME_TEST=1 for Docker tests')
    def test_fresh_install_recreation_and_upgrade_keep_users_and_data(self):
        try:
            self.compose('up', '-d', '--wait', '--wait-timeout', '180', 'db')
            for office in ['bo', 'fo']:
                self.compose('run', '--rm', '--no-deps', office + '-init')
            defaults = self.compose('exec', '-T', 'db', 'sh', '-ec',
                'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; '
                'exec mariadb --user=root --batch --skip-column-names -e '
                '"SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA '
                "WHERE SCHEMA_NAME IN ('ansible_common', 'ansible_master', 'ansible_cli')\"").stdout
            self.assertEqual(['utf8mb4\tutf8mb4_general_ci'] * 3, defaults.strip().splitlines())
            self.compose('up', '-d', '--wait', '--wait-timeout', '180', 'bo', 'fo')
            self.login_both()
            for office in ['bo', 'fo']:
                self.compose('exec', '-T', office, 'sh', '-c', 'echo preserved > data/runtime-test')
            started = time.monotonic()
            self.compose('stop', '--timeout', '5', 'bo', 'fo')
            self.assertLess(time.monotonic() - started, 5)
            for office in ['bo', 'fo']:
                container = self.compose('ps', '--all', '--quiet', office).stdout.strip()
                self.assertEqual('0', command('docker', 'inspect', '--format',
                    '{{.State.ExitCode}}', container).stdout.strip())
            self.compose('run', '--rm', '--no-deps', 'bo-init', 'backup')
            self.assertTrue(list((self.directory / 'backups').glob('*/COMPLETE')))
            # Even if initial password variables change, an upgrade must not reseed or reset users.
            for office in ['bo', 'fo']:
                (self.directory / 'secrets' / (office + '_admin_password')).write_text(secrets.token_hex(24))
                self.compose('run', '--rm', '--no-deps', office + '-init')
            self.compose('up', '-d', '--force-recreate', '--wait', '--wait-timeout', '180', 'bo', 'fo')
            self.login_both()
            for office in ['bo', 'fo']:
                self.assertEqual('preserved', self.compose('exec', '-T', office, 'cat', 'data/runtime-test').stdout.strip())
            probe = '''$c=require 'config/autoload/local.php';$p=$c['doctrine']['connection']['orm_default']['params'];
                $db=new PDO('mysql:host=db;dbname='.$p['dbname'],$p['user'],$p['password']);
                $db->query('SELECT COUNT(*) FROM phinxlog');
                try{$db->exec('CREATE TABLE denied_probe (id INT)');exit(1);}catch(PDOException $e){exit($e->getCode()==='42000'?0:2);}'''
            self.compose('exec', '-T', 'fo', 'php', '-r', probe)
        finally:
            self.compose('--profile', 'initialize', 'down', '--volumes', check=False)

    def login_both(self):
        for office in ['bo', 'fo']:
            self.assertEqual('apache2', self.compose('exec', '-T', office,
                'cat', '/proc/1/comm').stdout.strip())
            self.compose('exec', '-T', '--user', 'www-data', office, 'sh', '-ec',
                'test ! -w public/index.php && test ! -w vendor/autoload.php '
                '&& test -w data && test -w public/captcha')
            base_url = 'http://127.0.0.1:' + str(self.values['monarc_ghcr_' + office + '_port'])
            # Filtered release contexts must preserve bundles and flag symlink targets.
            for path, content_type in [('/js/angular-common-libs.js', 'javascript'),
                                       ('/css/angular-common-libs.css', 'text/css'),
                                       ('/js/translations.js', 'javascript'),
                                       ('/flags/4x3/lu.svg', 'image/svg+xml')]:
                with urllib.request.urlopen(base_url + path) as asset:
                    self.assertEqual(200, asset.status)
                    self.assertIn(content_type, asset.headers['Content-Type'])
                    self.assertTrue(asset.read(1))
            payload = json.dumps({'login': 'admin@admin.localhost',
                                  'password': self.values['monarc_ghcr_' + office + '_admin_password']}).encode()
            request = urllib.request.Request(base_url + '/auth',
                                             data=payload, headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(request) as response:
                self.assertEqual(200, response.status)
                body = json.load(response)
                self.assertTrue(body.get('token') or body.get('access_token'), 'Authentication token missing')


if __name__ == '__main__':
    unittest.main(verbosity=2)
