"""Exercise optional stats rendering and the published image in disposable containers."""
import json
import os
import secrets
import socket
import urllib.error
import urllib.request
import uuid

import test_ghcr_deployment as deployment


class GhcrStatsTest(deployment.GhcrDeploymentTest):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        cls.extra_values = {
            'monarc_ghcr_stats_enabled': True,
            'monarc_ghcr_stats_image': os.environ.get('MONARC_TEST_STATS_IMAGE',
                'ghcr.io/monarc-project/stats-service@sha256:95c6929b51f51c21ee65a811854654bba90c7b95a01c9b12a7a82bb834599c5b'),
            'monarc_ghcr_stats_port': port,
            'monarc_ghcr_stats_public_url': 'https://stats.monarc.test',
            'monarc_ghcr_stats_db_password': secrets.token_hex(24) + "'@$:/%",
            'monarc_ghcr_stats_secret_key': secrets.token_hex(24),
            'monarc_ghcr_stats_api_key': secrets.token_hex(24),
        }
        super().setUpClass()
        cls.platform = cls.directory / 'stats-platform.yml'
        cls.platform.write_text('services:\n  stats-service:\n    platform: linux/amd64\n'
                                '  stats-init:\n    platform: linux/amd64\n')

    def compose(self, *args, check=True):
        # v0.6.0 is amd64-only. Emulate it in local ARM tests; deployment preflight
        # requires a native x86-64 server rather than silently enabling emulation.
        return super().compose('-f', str(self.platform), *args, check=check)

    def test_stats_configuration_uses_secrets_internal_port_and_persistent_storage(self):
        data = json.loads(self.compose('--profile', 'initialize', 'config', '--format', 'json').stdout)
        services = data['services']
        self.assertNotIn('ports', services['stats-db'])
        self.assertEqual('127.0.0.1', services['stats-service']['ports'][0]['host_ip'])
        self.assertEqual(5000, services['stats-service']['ports'][0]['target'])
        self.assertEqual('gunicorn', services['stats-service']['command'][0])
        self.assertEqual('ansible.py', services['stats-service']['environment']['STATS_CONFIG'])
        self.assertNotIn('DB_PASSWORD', services['stats-service']['environment'])
        mounts = {mount['target']: mount for mount in services['stats-service']['volumes']}
        self.assertNotIn('/app', mounts)
        self.assertTrue(mounts['/app/instance/ansible.py']['read_only'])
        self.assertIn("http://stats-service:5000", (self.directory / 'config/fo.local.php').read_text())
        self.assertNotIn("http://stats-service:5000", (self.directory / 'config/bo.local.php').read_text())
        source = (self.directory / 'config/stats.py').read_text()
        self.assertNotIn(self.values['monarc_ghcr_stats_db_password'], source)
        self.assertNotIn(self.values['monarc_ghcr_stats_secret_key'], source)
        compile(source, 'stats.py', 'exec')

    def test_preflight_rejects_stats_wrong_image_architecture_and_missing_secrets(self):
        values = {**self.values,
            'monarc_ghcr_fo_image': 'ghcr.io/monarc-project/monarcappfo:v2.14.3',
            'monarc_ghcr_bo_image': 'ghcr.io/monarc-project/monarcappbo:v2.14.3',
            'monarc_ghcr_backup_directory': '/opt/monarc-test/backups',
            'ansible_facts': {'distribution': 'Ubuntu', 'distribution_version': '26.04', 'architecture': 'x86_64'},
        }
        for overrides in [
            {'monarc_ghcr_stats_image': 'ghcr.io/monarc-project/monarcappfo-stats:v0.6.0'},
            {'monarc_ghcr_stats_image': 'ghcr.io/monarc-project/stats-service:latest'},
            {'monarc_ghcr_stats_api_key': ''},
            {'monarc_ghcr_stats_port': self.values['monarc_ghcr_fo_port']},
            {'ansible_facts': {'distribution': 'Ubuntu', 'distribution_version': '26.04', 'architecture': 'aarch64'}},
        ]:
            selected = {**values, **overrides}
            play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                'vars': selected, 'tasks': [{'ansible.builtin.include_role':
                    {'name': 'monarc-ghcr', 'tasks_from': 'validate'}}]}]
            path = self.directory / 'stats-preflight.json'
            path.write_text(json.dumps(play))
            result = deployment.command('ansible-playbook', '-i', 'localhost,', str(path),
                '-e', json.dumps(selected), env=self.environment, check=False)
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)

    def test_split_compose_keeps_stats_private_and_bypasses_http_proxy(self):
        values = {**self.values, 'monarc_ghcr_proxy_network': 'test-proxy',
            'monarc_ghcr_data_directory': '/var/lib/monarc-data/test',
            'monarc_ghcr_https_proxy': 'http://proxy.monarc.test:3128',
            'monarc_ghcr_http_proxy': 'http://proxy.monarc.test:3128'}
        tasks = []
        for source, target in [('compose-entry.yml.j2', 'stats-entry.yml'),
                ('compose.bo.yml.j2', 'docker-compose.bo.yml'),
                ('compose.fo.yml.j2', 'docker-compose.fo.yml')]:
            tasks.append({'ansible.builtin.template': {
                'src': str(deployment.ROLE / 'templates' / source),
                'dest': str(self.directory / target), 'mode': '0600'}})
        play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
            'vars_files': [str(deployment.ROLE / 'defaults/main.yml')],
            'vars': values, 'tasks': tasks}]
        path = self.directory / 'stats-split.json'
        path.write_text(json.dumps(play))
        deployment.command('ansible-playbook', '-i', 'localhost,', str(path),
            '-e', json.dumps(values), env=self.environment)
        rendered = deployment.command('docker', 'compose', '-f', str(self.directory / 'stats-entry.yml'),
            '--profile', 'initialize', 'config', '--format', 'json')
        services = json.loads(rendered.stdout)['services']
        self.assertNotIn('ports', services['stats-service'])
        self.assertNotIn('ports', services['stats-db'])
        self.assertNotIn('proxy', services['stats-db'].get('networks', {}))
        self.assertIn(self.values['monarc_ghcr_project'] + '-stats',
            services['stats-service']['networks']['proxy']['aliases'])
        for service in ['fo', 'stats-service']:
            bypass = services[service]['environment']['no_proxy'].split(',')
            self.assertIn('stats-service', bypass)
            self.assertIn('stats-db', bypass)

    @deployment.unittest.skipUnless(os.environ.get('MONARC_GHCR_STATS_RUNTIME_TEST') == '1',
        'Set MONARC_GHCR_STATS_RUNTIME_TEST=1 for disposable published-image tests')
    def test_published_stats_image_initializes_authenticates_and_preserves_data(self):
        base = 'http://127.0.0.1:' + str(self.values['monarc_ghcr_stats_port'])
        token = self.values['monarc_ghcr_stats_api_key']

        def request(path, method='GET', payload=None, key=token):
            headers = {'Content-Type': 'application/json'}
            if key:
                headers['X-API-KEY'] = key
            data = json.dumps(payload).encode() if payload is not None else None
            return urllib.request.urlopen(urllib.request.Request(base + path,
                method=method, headers=headers, data=data), timeout=20)

        try:
            self.compose('up', '-d', '--wait', '--wait-timeout', '180', 'stats-db')
            self.compose('run', '--rm', '--no-deps', 'stats-init')
            self.compose('up', '-d', '--wait', '--wait-timeout', '180', 'stats-service')
            for key, status in [(None, 401), ('invalid', 403)]:
                with self.assertRaises(urllib.error.HTTPError) as error:
                    request('/api/v1/client/me', key=key)
                self.assertEqual(status, error.exception.code)
                error.exception.close()
            with request('/api/v1/client/me') as response:
                client = json.load(response)
                self.assertEqual('monarc-frontoffice', client['name'])
                self.assertEqual('1', str(client['role']))
            with self.assertRaises(urllib.error.HTTPError) as error:
                request('/api/v1/client/', 'POST', {
                    'name': 'denied', 'is_sharing_enabled': True, 'token': secrets.token_hex(24)})
            self.assertEqual(403, error.exception.code)
            error.exception.close()
            payload = [{'uuid': str(uuid.uuid4()), 'anr': str(uuid.uuid4()),
                'type': 'risk', 'date': '2026-12-01', 'data': {'label': 'Persisted 🔒'}}]
            with request('/api/v1/stats/', 'POST', payload) as response:
                self.assertEqual(201, response.status)
            self.compose('stop', 'stats-service')
            self.compose('run', '--rm', '--no-deps', 'stats-init')
            self.compose('up', '-d', '--force-recreate', '--wait', '--wait-timeout', '180', 'stats-service')
            with request('/api/v1/stats/', payload={'type': 'risk', 'get_last': True}) as response:
                self.assertEqual(payload[0]['data'], json.load(response)['data'][0]['data'])
            self.compose('exec', '-T', 'stats-db', 'psql', '-U', 'statsservice', '-d', 'statsservice',
                         '-c', "UPDATE client SET role=2 WHERE name='monarc-frontoffice'")
            self.assertNotEqual(0, self.compose('run', '--rm', '--no-deps', 'stats-init', check=False).returncode)
            self.compose('exec', '-T', 'stats-db', 'psql', '-U', 'statsservice', '-d', 'statsservice',
                         '-c', "UPDATE client SET role=1 WHERE name='monarc-frontoffice'")
            # A broken migration history must fail initialization, never stamp over it.
            self.compose('exec', '-T', 'stats-db', 'psql', '-U', 'statsservice', '-d', 'statsservice',
                         '-c', "UPDATE alembic_version SET version_num='missing_revision'")
            self.assertNotEqual(0, self.compose('run', '--rm', '--no-deps', 'stats-init', check=False).returncode)
        finally:
            self.compose('--profile', 'initialize', 'down', '--volumes', check=False)


if __name__ == '__main__':
    deployment.unittest.main(verbosity=2)
