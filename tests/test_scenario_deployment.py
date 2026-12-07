"""Render real Scenario deployment tasks locally; never deploy to an inventory host."""
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
import unittest
import urllib.error
import urllib.request

import test_ghcr_deployment as deployment
import test_ghcr_site as site


ROOT = deployment.ROOT
ROLE = ROOT / 'playbook/monarc-scenario'
command = deployment.command


class ScenarioDeploymentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = type('ScenarioFixture', (deployment.GhcrDeploymentTest,), {
            'extra_values': {
                'monarc_ghcr_scenario_fo_enabled': True,
                'monarc_ghcr_scenario_bo_enabled': True,
                'monarc_ghcr_scenario_image': 'ghcr.io/monarc-project/scenario-ui:v1.0.0-test',
                'monarc_ghcr_scenario_fo_bridge_token': secrets.token_hex(32) + "'$x",
                'monarc_ghcr_scenario_bo_bridge_token': secrets.token_hex(32) + "'$y",
            }})
        cls.fixture.setUpClass()

    def test_offices_have_separate_private_production_sidecars(self):
        fixture = self.fixture('test_second_render_is_unchanged')
        services = json.loads(fixture.compose('config', '--format', 'json').stdout)['services']
        for office in ['bo', 'fo']:
            ui = services['scenario-ui-' + office]
            self.assertNotIn('ports', ui)
            self.assertEqual({'default'}, set(ui['networks']))
            env = ui['environment']
            self.assertEqual('secure', env['SCENARIO_COOKIE_MODE'])
            self.assertEqual('production', env['SCENARIO_DEPLOYMENT_ENV'])
            self.assertEqual('backoffice' if office == 'bo' else 'frontoffice', env['SCENARIO_OFFICE'])
            self.assertEqual('http://' + office, env['SCENARIO_API_ORIGIN'])
            self.assertEqual('https://' + self.fixture.values['monarc_ghcr_' + office + '_domain'] +
                             '/api/scenario/v1/auth/bridge/consume', env['SCENARIO_LEGACY_BRIDGE_EXCHANGE_URL'])
            self.assertEqual(self.fixture.values['monarc_ghcr_scenario_' + office + '_bridge_token'],
                             env['SCENARIO_LEGACY_BRIDGE_SERVICE_TOKEN'].replace('$$', '$'))
            self.assertEqual('true', services[office]['environment']['MONARC_SCENARIO_ENABLED'])
            self.assertEqual({office}, set(ui['depends_on']))
            proxy = (self.fixture.directory / 'scripts' / ('scenario-' + office + '-proxy.conf')).read_text()
            self.assertIn('http://scenario-ui-' + office + ':3000', proxy)
            self.assertNotIn('http://scenario-ui-' + ('fo' if office == 'bo' else 'bo') + ':3000', proxy)
            self.assertIn('^(/scenario(?:/.*)?)$', proxy)

    @unittest.skipUnless(os.environ.get('MONARC_SCENARIO_RUNTIME_TEST') == '1',
                         'Set MONARC_SCENARIO_RUNTIME_TEST=1 for disposable Docker tests')
    def test_compose_delivers_exact_bridge_token_to_container(self):
        import hashlib

        fixture = self.fixture('test_second_render_is_unchanged')
        override = self.fixture.directory / 'scenario-image.json'
        override.write_text(json.dumps({'services': {'scenario-ui-bo': {
            'image': os.environ.get('MONARC_TEST_SCENARIO_IMAGE', 'ghcr.io/monarc-project/scenario-ui:latest')}}}))
        try:
            result = fixture.compose('-f', str(override), 'run', '--rm', '--no-deps', '--entrypoint',
                'node', 'scenario-ui-bo', '-e',
                "process.stdout.write(require('crypto').createHash('sha256').update(process.env.SCENARIO_LEGACY_BRIDGE_SERVICE_TOKEN).digest('hex'))")
            expected = hashlib.sha256(self.fixture.values['monarc_ghcr_scenario_bo_bridge_token'].encode()).hexdigest()
            self.assertEqual(expected, result.stdout.strip())
        finally:
            fixture.compose('down', '--remove-orphans')

    @unittest.skipUnless(os.environ.get('MONARC_SCENARIO_RUNTIME_TEST') == '1',
                         'Set MONARC_SCENARIO_RUNTIME_TEST=1 for disposable Docker tests')
    def test_apache_proxy_isolates_offices_and_preserves_same_origin_headers(self):
        directory = self.fixture.directory
        httpd = '''ServerRoot /usr/local/apache2
ServerName localhost
Listen 80
LoadModule mpm_event_module modules/mod_mpm_event.so
LoadModule unixd_module modules/mod_unixd.so
LoadModule authz_core_module modules/mod_authz_core.so
LoadModule headers_module modules/mod_headers.so
LoadModule proxy_module modules/mod_proxy.so
LoadModule proxy_http_module modules/mod_proxy_http.so
User daemon
Group daemon
ErrorLog /proc/self/fd/2
<Directory />
    Require all denied
</Directory>
Include /scenario-proxy.conf
'''
        (directory / 'httpd.conf').write_text(httpd)
        services = {}
        for office in ['fo', 'bo']:
            services['scenario-ui-' + office] = {
                'image': os.environ.get('MONARC_TEST_SCENARIO_IMAGE', 'ghcr.io/monarc-project/scenario-ui:latest'),
                'entrypoint': ['node', '-e', "require('http').createServer((q,s)=>s.end(JSON.stringify({office:process.env.OFFICE,path:q.url,proto:q.headers['x-forwarded-proto'],host:q.headers['x-forwarded-host']}))).listen(3000,'0.0.0.0')"],
                'environment': {'OFFICE': office}}
            services['proxy-' + office] = {
                'image': 'httpd:2.4-bookworm', 'ports': ['127.0.0.1::80'],
                'volumes': [str(directory / 'httpd.conf') + ':/usr/local/apache2/conf/httpd.conf:ro',
                    str(directory / 'scripts' / ('scenario-' + office + '-proxy.conf')) + ':/scenario-proxy.conf:ro']}
        path = directory / 'proxy-test.json'
        path.write_text(json.dumps({'services': services}))
        project = self.fixture.values['monarc_ghcr_project'] + '-proxy'

        def compose(*args):
            return command('docker', 'compose', '--project-name', project, '-f', str(path), *args)

        try:
            compose('up', '-d')
            for office in ['fo', 'bo']:
                port = compose('port', 'proxy-' + office, '80').stdout.strip()
                request = urllib.request.Request('http://' + port + '/scenario/health',
                                                  headers={'Host': office + '.example.test',
                                                           'X-Forwarded-Host': 'untrusted.invalid'})
                for attempt in range(40):
                    try:
                        with urllib.request.urlopen(request, timeout=2) as response:
                            result = json.load(response)
                        break
                    except (OSError, ValueError):
                        if attempt == 39:
                            raise
                        time.sleep(0.25)
                self.assertEqual({'office': office, 'path': '/scenario/health', 'proto': 'https',
                                  'host': office + '.example.test'}, result)
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen('http://' + port + '/scenario-other', timeout=2)
                self.assertIn(error.exception.code, [403, 404])
                error.exception.close()
        finally:
            compose('down', '--remove-orphans')

    def test_php_and_ui_receive_identical_bridge_credentials(self):
        directory = self.fixture.directory
        (directory / 'config/local.php.dist').write_text(
            "<?php return ['doctrine'=>['connection'=>['orm_default'=>['params'=>[]],"
            "'orm_cli'=>['params'=>[]]]]];")
        for office in ['bo', 'fo']:
            result = command('php', '-r', '$c=require $argv[1];echo json_encode($c["scenario"]);',
                             str(directory / 'config' / (office + '.local.php')))
            config = json.loads(result.stdout)
            self.assertTrue(config['enabled'])
            self.assertEqual(480, config['sessionTtl'])
            self.assertEqual({'mode': 'legacy'}, config['identity'])
            self.assertEqual(self.fixture.values['monarc_ghcr_scenario_' + office + '_bridge_token'],
                             config['legacyBridgeServiceToken'])

    def test_preflight_guards_pins_tokens_ttl_and_unsupported_bo_prefix(self):
        values = {**self.fixture.values,
                  'monarc_ghcr_fo_image': 'ghcr.io/monarc-project/monarcappfo:v2.14.3',
                  'monarc_ghcr_bo_image': 'ghcr.io/monarc-project/monarcappbo:v2.14.3',
                  'monarc_ghcr_backup_directory': '/opt/monarc-test/backups',
                  'ansible_facts': {'distribution': 'Ubuntu', 'distribution_version': '26.04',
                                    'architecture': 'x86_64'}}
        for overrides, valid in [({}, True),
                ({'monarc_ghcr_scenario_image': 'ghcr.io/monarc-project/scenario-ui:latest'}, False),
                ({'monarc_ghcr_scenario_image': ''}, False),
                ({'monarc_ghcr_scenario_fo_bridge_token': 'short'}, False),
                ({'monarc_ghcr_scenario_bo_bridge_token': values['monarc_ghcr_scenario_fo_bridge_token']}, False),
                ({'monarc_ghcr_scenario_session_ttl': 0}, False),
                ({'monarc_ghcr_bo_path': '/bo', 'monarc_ghcr_manage_apache': False,
                  'monarc_ghcr_bo_domain': values['monarc_ghcr_fo_domain']}, False),
                ({'monarc_ghcr_bo_path': '/bo', 'monarc_ghcr_manage_apache': False,
                  'monarc_ghcr_bo_domain': values['monarc_ghcr_fo_domain'],
                  'monarc_ghcr_scenario_bo_enabled': False}, True)]:
            with self.subTest(overrides=list(overrides)):
                selected = {**values, **overrides}
                play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                         'vars_files': [str(deployment.ROLE / 'defaults/main.yml')],
                         'vars': selected, 'tasks': [{'ansible.builtin.include_role':
                             {'name': 'monarc-ghcr', 'tasks_from': 'validate'}}]}]
                path = self.fixture.directory / 'scenario-preflight.json'
                path.write_text(json.dumps(play))
                values_path = self.fixture.directory / 'scenario-values.json'
                values_path.write_text(json.dumps(selected))
                result = command('ansible-playbook', '-i', 'localhost,', str(path),
                                 '-e', '@' + str(values_path),
                                 env=self.fixture.environment, check=False)
                self.assertEqual(valid, result.returncode == 0, result.stdout + result.stderr)

    def test_split_site_compose_keeps_fo_sidecar_on_pair_private_network(self):
        fixture = type('SiteScenarioFixture', (site.SiteDeploymentTest,), {})
        fixture.setUpClass()
        for pair in fixture.pairs:
            pair['values'].update({
                'monarc_ghcr_scenario_fo_enabled': True,
                'monarc_ghcr_scenario_image': self.fixture.values['monarc_ghcr_scenario_image'],
                'monarc_ghcr_scenario_fo_bridge_token': secrets.token_hex(32)})
        fixture.render()
        instance = fixture('test_split_compose_uses_private_databases_unique_aliases_and_bind_mounts')
        for pair in fixture.pairs:
            services = json.loads(instance.compose(pair, 'config', '--format', 'json').stdout)['services']
            self.assertIn('scenario-ui-fo', services)
            self.assertNotIn('scenario-ui-bo', services)
            self.assertEqual({'default'}, set(services['scenario-ui-fo']['networks']))


class NativeScenarioTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='monarc-native-scenario-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.environment = {**os.environ, 'ANSIBLE_CONFIG': str(ROOT / 'ghcr/ansible.cfg'),
                            'ANSIBLE_LOCAL_TEMP': str(self.directory / 'tmp')}
        self.instance = {'name': 'tenant-a', 'office': 'frontoffice', 'port': 18681,
                         'origin': 'https://tenant-a.example.test', 'token': secrets.token_hex(32),
                         'session_ttl': 480}

    def run_play(self, tasks, values, check=True):
        play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                 'vars_files': [str(ROLE / 'defaults/main.yml')], 'vars': values, 'tasks': tasks}]
        path = self.directory / 'play.json'
        path.write_text(json.dumps(play))
        values_path = self.directory / 'values.json'
        values_path.write_text(json.dumps(values))
        return command('ansible-playbook', '-i', 'localhost,', str(path),
                       '-e', '@' + str(values_path),
                       env=self.environment, check=check)

    def test_native_compose_is_loopback_only_and_uses_secure_public_bridge(self):
        destination = self.directory / 'compose.yml'
        self.run_play([{'ansible.builtin.template': {
            'src': str(ROLE / 'templates/compose.yml.j2'), 'dest': str(destination)}}], {
                'monarc_scenario_instances': [self.instance],
                'monarc_scenario_image': 'ghcr.io/monarc-project/scenario-ui:v1.0.0-test'})
        services = json.loads(command('docker', 'compose', '-f', str(destination),
                                     'config', '--format', 'json').stdout)['services']
        service = services['tenant-a']
        self.assertEqual('127.0.0.1', service['ports'][0]['host_ip'])
        self.assertEqual(self.instance['origin'], service['environment']['SCENARIO_API_ORIGIN'])
        self.assertEqual(self.instance['origin'] + '/api/scenario/v1/auth/bridge/consume',
                         service['environment']['SCENARIO_LEGACY_BRIDGE_EXCHANGE_URL'])

    def test_native_preflight_rejects_path_origins_and_duplicate_ports(self):
        tasks = [{'ansible.builtin.include_role': {'name': 'monarc-scenario', 'tasks_from': 'validate'}}]
        for instances, valid in [([self.instance], True),
                ([{**self.instance, 'origin': 'https://example.test/tenant'}], False),
                ([self.instance, {**self.instance, 'name': 'tenant-b', 'origin': 'https://tenant-b.test'}], False),
                ([{**self.instance, 'token': ''}], False)]:
            result = self.run_play(tasks, {'monarc_scenario_instances': instances,
                'monarc_scenario_image': 'ghcr.io/monarc-project/scenario-ui:v1.0.0-test'}, check=False)
            self.assertEqual(valid, result.returncode == 0, result.stdout + result.stderr)

    def test_native_office_integration_builds_scoped_instance_lists(self):
        client = {'name': 'tenant-a', 'scenario_enabled': True, 'scenario_ui_port': 18681,
                  'scenario_public_origin': self.instance['origin'],
                  'scenario_bridge_token': self.instance['token']}
        # Exercise the actual nested-role variable/template resolution without dependencies or deployment.
        for office in ['fo', 'bo']:
            self.run_play([{'ansible.builtin.include_tasks':
                str(ROOT / ('playbook/monarc' + office + '/tasks/scenario.yml'))}], {
                    'role_path': str(ROOT / ('playbook/monarc' + office)),
                    'monarc_scenario_phase': 'validate', 'clients': {'tenant-a': client},
                    'monarc_scenario_image': 'ghcr.io/monarc-project/scenario-ui:v1.0.0-test',
                    'monarcbo_scenario_enabled': True, 'monarcbo_scenario_session_ttl': 480,
                    'monarcbo_scenario_ui_port': 18682,
                    'monarcbo_scenario_public_origin': 'https://bo.example.test',
                    'monarcbo_scenario_bridge_token': secrets.token_hex(32)})

    def test_native_php_config_and_proxy_match_enabled_and_disabled_modes(self):
        fo_template = ROOT / 'playbook/monarcfo/templates/client_config.php.j2'
        self.assertEqual(fo_template.read_text(),
                         (ROOT / 'playbook/monarcfo-update/templates/client_config.php.j2').read_text())
        app = self.directory / 'app'
        app.mkdir()
        (app / 'package.json').write_text('{"version":"test"}')
        for enabled in [False, True]:
            client = {'name': 'tenant-a', 'mysql_password': 'test-only', 'salt': 'test-only',
                      'statsToken': 'test-only', 'scenario_enabled': enabled,
                      'scenario_ui_port': 18681, 'scenario_public_origin': self.instance['origin'],
                      'scenario_bridge_token': self.instance['token']}
            values = {'item': {'key': 'tenant-a', 'value': client},
                      'master': '127.0.0.1', 'protocol': 'https', 'publicHost': 'monarc.example.test',
                      'env_prefix': '', 'bourlalias': 'bo', 'emailFrom': 'test@example.test',
                      'monarc_statsservice_url': 'https://stats.example.test/service',
                      'monarc_statsservice_port': 5000, 'monarc_sql_password': 'test-only',
                      'monarcbo_scenario_enabled': enabled, 'monarcbo_scenario_session_ttl': 480,
                      'monarcbo_scenario_ui_port': 18682,
                      'monarcbo_scenario_public_origin': 'https://bo.example.test',
                      'monarcbo_scenario_bridge_token': self.instance['token']}
            tasks = []
            for office in ['fo', 'bo']:
                for src, dest in [('client_config.php.j2' if office == 'fo' else 'local.php.j2', office + '.php'),
                                  ('client_apache.conf.j2' if office == 'fo' else 'apache_vhost_conf.j2', office + '.conf')]:
                    tasks.append({'ansible.builtin.template': {
                        'src': str(ROOT / ('playbook/monarc' + office + '/templates') / src),
                        'dest': str(self.directory / dest)}})
            self.run_play(tasks, values)
            for office in ['fo', 'bo']:
                php = self.directory / (office + '.php')
                command('php', '-l', str(php))
                result = command('php', '-r', '$c=require $argv[1];echo json_encode([$c["scenario"],$c["publicHost"]]);',
                                 str(php), env={**os.environ, 'APP_DIR': str(app)})
                scenario, origin = json.loads(result.stdout)
                self.assertEqual(enabled, scenario['enabled'])
                self.assertEqual(self.instance['token'], scenario['legacyBridgeServiceToken'])
                self.assertEqual(('https://tenant-a.example.test' if office == 'fo' else 'https://bo.example.test')
                                 if enabled else 'https://monarc.example.test/' + ('tenant-a' if office == 'fo' else 'bo'), origin)
                proxy = (self.directory / (office + '.conf')).read_text()
                self.assertEqual(enabled, 'ProxyPassMatch' in proxy)


if __name__ == '__main__':
    unittest.main(verbosity=2)
