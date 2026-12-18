"""Render the real site templates; opt into disposable Docker integration tests."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import unittest
import urllib.request
import yaml

import test_ghcr_deployment as legacy

ROOT = legacy.ROOT
ROLE = legacy.ROLE
SITE = ROOT / 'playbook/monarc-ghcr-site'
command = legacy.command


class SiteDeploymentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        legacy.GhcrDeploymentTest.setUpClass()
        cls.fixture = legacy.GhcrDeploymentTest
        cls.directory = cls.fixture.directory
        cls.environment = cls.fixture.environment
        cls.network = cls.fixture.values['monarc_ghcr_project'] + '-proxy'
        cls.pairs = []
        for name in ['site-a', 'site-b']:
            path = cls.directory / name
            for subdirectory in ['config', 'scripts', 'secrets', 'backups']:
                (path / subdirectory).mkdir(parents=True, exist_ok=True)
            values = {**cls.fixture.values,
                'monarc_ghcr_project': 'monarc-' + name + '-' + secrets.token_hex(4),
                'monarc_ghcr_directory': str(path),
                'monarc_ghcr_data_directory': str(cls.directory / 'data' / name),
                'monarc_ghcr_backup_directory': str(path / 'backups'),
                'monarc_ghcr_proxy_network': cls.network,
                'monarc_ghcr_bo_path': '/bo',
                'monarc_ghcr_fo_domain': name + '.monarc.test',
                'monarc_ghcr_bo_domain': name + '.monarc.test',
                'monarc_ghcr_common_database': name.replace('-', '_') + '_common',
                'monarc_ghcr_fo_database': name.replace('-', '_') + '_fo',
                'monarc_ghcr_bo_database': name.replace('-', '_') + '_bo',
                'monarc_ghcr_fo_user': name.replace('-', '_') + '_fo',
                'monarc_ghcr_bo_user': name.replace('-', '_') + '_bo',
            }
            if name == 'site-b':
                values['monarc_ghcr_db_buffer_pool_size'] = '256M'
            for office in ['fo', 'bo']:
                for leaf in ['data', 'captcha']:
                    Path(values['monarc_ghcr_data_directory'] + '-' + office, leaf).mkdir(parents=True)
            Path(values['monarc_ghcr_data_directory']).parent.joinpath('database', name).mkdir(parents=True)
            for filename in ['initialize.php', 'start.sh']:
                shutil.copyfile(ROLE / 'files' / filename, path / 'scripts' / filename)
            for secret in ['db_admin_password', 'fo_admin_password', 'bo_admin_password']:
                (path / 'secrets' / secret).write_text(values['monarc_ghcr_' + secret])
            cls.pairs.append({'name': name, 'directory': path, 'values': values})
        cls.render()

    @classmethod
    def render(cls):
        tasks = []
        for pair in cls.pairs:
            for source, target in [('compose-entry.yml.j2', 'compose.yml'),
                    ('compose.bo.yml.j2', 'docker-compose.bo.yml'),
                    ('compose.fo.yml.j2', 'docker-compose.fo.yml'),
                    ('bo.local.php.j2', 'config/bo.local.php'), ('fo.local.php.j2', 'config/fo.local.php')]:
                tasks.append({'ansible.builtin.template': {'src': str(ROLE / 'templates' / source),
                    'dest': str(pair['directory'] / target), 'mode': '0644'}, 'vars': pair['values']})
        cls.site = {
            'monarc_site_rpx_project': cls.network,
            'monarc_site_directory': str(cls.directory),
            'monarc_site_data_directory': str(cls.directory / 'data'),
            'monarc_site_network': cls.network,
            'monarc_site_pairs': [{'name': p['values']['monarc_ghcr_project'][len('monarc-'):],
                'domain': p['values']['monarc_ghcr_fo_domain']} for p in cls.pairs],
        }
        (cls.directory / 'rpx' / 'apache').mkdir(parents=True, exist_ok=True)
        for source, target in [('docker-compose.yml.j2', 'docker-compose.yml'),
                ('httpd.conf.j2', 'apache/httpd.conf'), ('https.conf.j2', 'apache/https.conf'),
                ('renew.sh.j2', 'renew.sh')]:
            tasks.append({'ansible.builtin.template': {'src': str(SITE / 'templates' / source),
                'dest': str(cls.directory / 'rpx' / target), 'mode': '0644'}, 'vars': cls.site})
        play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                 'vars_files': [str(ROLE / 'defaults/main.yml'), str(SITE / 'defaults/main.yml')],
                 'tasks': tasks}]
        path = cls.directory / 'site-render.json'
        path.write_text(json.dumps(play))
        command('ansible-playbook', '-i', 'localhost,', str(path), env=cls.environment)

    def compose(self, pair, *args, check=True):
        return command('docker', 'compose', '--project-directory', str(pair['directory']),
                       '-f', str(pair['directory'] / 'compose.yml'), *args, check=check)

    def rpx(self, *args, check=True):
        return command('docker', 'compose', '--project-directory', str(self.directory / 'rpx'),
                       '-f', str(self.directory / 'rpx' / 'docker-compose.yml'), *args, check=check)

    def test_split_compose_uses_private_databases_unique_aliases_and_bind_mounts(self):
        for pair in self.pairs:
            config = json.loads(self.compose(pair, '--profile', 'initialize', 'config', '--format', 'json').stdout)
            expected_size = pair['values'].get('monarc_ghcr_db_buffer_pool_size', '512M')
            self.assertEqual(['--innodb-buffer-pool-size=' + expected_size],
                             config['services']['db']['command'])
            self.assertNotIn('ports', config['services']['db'])
            self.assertNotIn('proxy', config['services']['db'].get('networks', {}))
            for office in ['fo', 'bo']:
                app = config['services'][office]
                self.assertNotIn('ports', app)
                self.assertFalse(app.get('secrets'))
                self.assertIn(pair['values']['monarc_ghcr_project'] + '-' + office, app['networks']['proxy']['aliases'])
                mounts = {m['target']: m for m in app['volumes']}
                self.assertEqual('bind', mounts['/var/www/html/monarc/data']['type'])
                self.assertNotIn('/var/www/html/monarc', mounts)
            self.assertIn('https://' + pair['values']['monarc_ghcr_bo_domain'] + '/bo',
                          (pair['directory'] / 'config/bo.local.php').read_text())
        command('sh', '-n', str(self.directory / 'rpx' / 'renew.sh'))

    def test_site_preflight_accepts_restore_layout_and_rejects_bad_pairs(self):
        pairs = []
        credentials = {}
        for p in self.pairs:
            pairs.append({'name': p['name'], 'domain': p['name'] + '.monarc.test',
                'fo_image': 'ghcr.io/monarc-project/monarcappfo:v2.14.3',
                'bo_image': 'ghcr.io/monarc-project/monarcappbo@sha256:' + 'b' * 64,
                'common_database': p['values']['monarc_ghcr_common_database'],
                'fo_database': p['values']['monarc_ghcr_fo_database'],
                'bo_database': p['values']['monarc_ghcr_bo_database'],
                'fo_user': p['values']['monarc_ghcr_fo_user'], 'bo_user': p['values']['monarc_ghcr_bo_user']})
            credentials[p['name']] = {name: secrets.token_hex(24) for name in [
                'db_admin_password', 'fo_db_password', 'bo_db_password', 'fo_admin_password', 'bo_admin_password']}
        existing_pairs = [{**pair, 'name': name}
                          for pair, name in zip(pairs, ['formation', 'stage'])]
        existing_credentials = {pair['name']: credentials[original['name']]
                                for pair, original in zip(existing_pairs, pairs)}
        for overrides, valid in [({}, True),
                                 ({'monarc_site_pairs': [{**pairs[0], 'db_buffer_pool_size': '1G'}, pairs[1]]}, True),
                                 ({'monarc_site_pairs': [pairs[0], {**pairs[1], 'db_buffer_pool_size': 'invalid'}]}, False),
                                 ({'monarc_site_pairs': existing_pairs,
                                   'monarc_site_secrets': existing_credentials}, True),
                                 ({'monarc_site_phase': 'destroy'}, False),
                                 ({'monarc_site_directory': '/tmp/unmanaged'}, False),
                                 ({'monarc_site_pairs': [pairs[0], pairs[0]]}, False),
                                 ({'monarc_site_pairs': [pairs[0], {**pairs[1], 'name': pairs[0]['name']}]}, False),
                                 ({'monarc_site_pairs': [pairs[0], {**pairs[1], 'name': '../escape'}]}, False)]:
            values = {'monarc_site_pairs': pairs, 'monarc_site_secrets': credentials,
                      'monarc_site_email': 'admin@monarc.test',
                      'ansible_facts': {'distribution': 'Ubuntu', 'distribution_version': '26.04', 'architecture': 'aarch64'},
                      **overrides}
            play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                     'vars_files': [str(SITE / 'defaults/main.yml')],
                     'vars': values,
                     'tasks': [
                         {'ansible.builtin.include_role': {'name': 'monarc-ghcr-site', 'tasks_from': 'validate'}},
                         {'ansible.builtin.assert': {'that': [
                             "'monarc-' ~ item.name ~ '-fo' in monarc_site_no_proxy.split(',')",
                             "'monarc-' ~ item.name ~ '-bo' in monarc_site_no_proxy.split(',')",
                             "'db' in monarc_site_no_proxy.split(',')",
                         ]}, 'loop': '{{ monarc_site_pairs }}'},
                     ]}]
            path = self.directory / 'site-preflight.json'
            path.write_text(json.dumps(play))
            result = command('ansible-playbook', '-i', 'localhost,', str(path),
                             '-e', json.dumps(values), env=self.environment, check=False)
            self.assertEqual(valid, result.returncode == 0, result.stdout + result.stderr)

    def test_renewal_reloads_successful_certificates_and_retains_failure_status(self):
        binaries = self.directory / 'fake-bin'
        binaries.mkdir(exist_ok=True)
        docker = binaries / 'docker'
        docker.write_text('''#!/bin/sh
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$*" in
  *'certbot renew'*)
    if [ "${FAKE_RENEWED:-0}" = 1 ]; then touch "$FAKE_RENEW_MARKER"; fi
    exit "${FAKE_RENEW_STATUS:-0}";;
  *'httpd -t'*) exit "${FAKE_CONFIG_STATUS:-0}";;
esac
''')
        docker.chmod(0o700)
        marker = self.directory / 'data/rpx/acme/.renewed'
        marker.parent.mkdir(parents=True, exist_ok=True)
        log = self.directory / 'renew-docker.log'
        environment = {**os.environ, 'PATH': str(binaries) + os.pathsep + os.environ['PATH'],
                       'FAKE_DOCKER_LOG': str(log), 'FAKE_RENEW_MARKER': str(marker)}
        script = str(self.directory / 'rpx/renew.sh')
        command('sh', script, env=environment)
        self.assertNotIn('graceful', log.read_text())
        for renewal_status in ['0', '1']:
            log.write_text('')
            result = command('sh', script, env={**environment, 'FAKE_RENEWED': '1',
                              'FAKE_RENEW_STATUS': renewal_status}, check=False)
            self.assertEqual(int(renewal_status), result.returncode)
            self.assertLess(log.read_text().index('httpd -t'), log.read_text().index('httpd -k graceful'))
            self.assertFalse(marker.exists())
        log.write_text('')
        result = command('sh', script, env={**environment, 'FAKE_RENEWED': '1',
                         'FAKE_CONFIG_STATUS': '1'}, check=False)
        self.assertNotEqual(0, result.returncode)
        self.assertNotIn('graceful', log.read_text())
        self.assertTrue(marker.exists())
        marker.unlink()

    @unittest.skipUnless(os.environ.get('MONARC_GHCR_RUNTIME_TEST') == '1', 'Set MONARC_GHCR_RUNTIME_TEST=1')
    def test_restore_and_four_application_https_routing(self):
        tasks = yaml.safe_load((ROLE / 'tasks/deploy.yml').read_text())
        guard = next(task for task in tasks if task['name'].startswith('Require browser storage isolation'))
        for image, phase, valid in [
                (self.fixture.values['monarc_ghcr_bo_image'], 'deploy', True),
                (os.environ.get('MONARC_TEST_OLD_BO_IMAGE', 'monarc-b13-bo:20261130'), 'deploy', False),
                (os.environ.get('MONARC_TEST_OLD_BO_IMAGE', 'monarc-b13-bo:20261130'), 'prepare', True)]:
            path = self.directory / 'storage-image-guard.json'
            path.write_text(json.dumps([{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                'vars': {'monarc_ghcr_phase': phase, 'monarc_ghcr_bo_path': '/bo', 'monarc_ghcr_bo_image': image},
                'tasks': [yaml.safe_load((SITE / 'tasks/deploy.yml').read_text())[0], guard]}]))
            result = command('ansible-playbook', '-i', 'localhost,', str(path), env=self.environment, check=False)
            self.assertEqual(valid, result.returncode == 0, result.stdout + result.stderr)
        command('docker', 'network', 'create', self.network)
        try:
            for pair in self.pairs:
                for office in ['bo', 'fo']:
                    values = pair['values']
                    command('docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'bash',
                        '-v', values['monarc_ghcr_data_directory'] + '-' + office + '/data:/target',
                        values['monarc_ghcr_' + office + '_image'], '-ec',
                        'cp -an /var/www/html/monarc/data/. /target/; chown -R 33:33 /target')
                self.compose(pair, 'up', '-d', '--wait', '--wait-timeout', '180', 'db')
                rejected = self.compose(pair, 'run', '--rm', '--no-deps', '-e',
                    'MONARC_INITIALIZATION_MODE=restore', 'bo-init', check=False)
                self.assertNotEqual(0, rejected.returncode)
                self.assertIn('Restore ', rejected.stderr)
                for office in ['bo', 'fo']:
                    self.compose(pair, 'run', '--rm', '--no-deps', office + '-init')
                self.compose(pair, 'run', '--rm', '--no-deps', 'bo-init', 'backup')
                dump = next((pair['directory'] / 'backups').glob('*/databases.sql')).read_text()
                # Restore a real SQL dump and discard deployment state as for an unmanaged installation.
                restored = self.compose(pair, 'exec', '-T', 'db', 'sh', '-ec',
                    'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; '
                    'exec mariadb --user=root --execute="SELECT COUNT(*) FROM ' + pair['values']['monarc_ghcr_fo_database'] + '.users"').stdout
                self.assertIn('1', restored)
                import_result = subprocess.run([
                    'docker', 'compose', '--project-directory', str(pair['directory']),
                    'exec', '-T', 'db', 'sh', '-ec',
                    'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb --user=root'],
                    input=dump, text=True, capture_output=True, timeout=120)
                self.assertEqual(0, import_result.returncode, import_result.stderr)
                for office in ['bo', 'fo']:
                    self.compose(pair, 'run', '--rm', '--no-deps', '--entrypoint', 'sh', office + '-init',
                        '-ec', 'rm -f data/.ansible-*')
                    (pair['directory'] / 'secrets' / (office + '_admin_password')).write_text(secrets.token_hex(24))
                pair['values']['monarc_ghcr_initialization_mode'] = 'restore'
            self.render()
            for pair in self.pairs:
                for office in ['bo', 'fo']:
                    self.compose(pair, 'run', '--rm', '--no-deps', office + '-init')
                self.compose(pair, 'up', '-d', '--wait', '--wait-timeout', '180', 'fo', 'bo')
                self.assertEqual('restore', json.loads(self.compose(pair, '--profile', 'initialize',
                    'config', '--format', 'json').stdout)['services']['bo-init']['environment']['MONARC_INITIALIZATION_MODE'])
                # Check the grant with the configured FO credentials, not root.
                probe = "$c=require 'config/autoload/local.php';$p=$c['doctrine']['connection']['orm_default']['params'];" \
                    "$d=new PDO('mysql:host=db;dbname='.$p['dbname'],$p['user'],$p['password']);" \
                    "$d->query('SELECT COUNT(*) FROM phinxlog');try{$d->exec('CREATE TABLE denied_probe (id INT)');exit(1);}" \
                    "catch(PDOException $e){exit($e->getCode()==='42000'?0:2);}"
                self.compose(pair, 'exec', '-T', 'fo', 'php', '-r', probe)
            self.check_proxy()
        finally:
            self.rpx('--profile', 'certificates', 'down', check=False)
            for pair in self.pairs:
                self.compose(pair, '--profile', 'initialize', 'down', '--volumes', check=False)
            command('docker', 'network', 'rm', self.network, check=False)

    def check_proxy(self):
        certificates = self.directory / 'data' / 'rpx' / 'certificates'
        acme = self.directory / 'data' / 'rpx' / 'acme' / '.well-known' / 'acme-challenge'
        acme.mkdir(parents=True, exist_ok=True)
        (acme / 'probe').write_text('acme-webroot-ok')
        for pair in self.pairs:
            target = certificates / 'live' / pair['values']['monarc_ghcr_fo_domain']
            target.mkdir(parents=True, exist_ok=True)
            command('openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=' + pair['values']['monarc_ghcr_fo_domain'],
                    '-keyout', str(target / 'privkey.pem'), '-out', str(target / 'fullchain.pem'))
        compose_path = self.directory / 'rpx' / 'docker-compose.yml'
        config = yaml.safe_load(compose_path.read_text())
        config['services']['rpx']['ports'] = ['127.0.0.1::80', '127.0.0.1::443']
        compose_path.write_text(yaml.safe_dump(config))
        tls_path = self.directory / 'rpx/apache/https.conf'
        tls_configuration = tls_path.read_text()
        tls_path.unlink()
        self.rpx('run', '--rm', '--no-deps', 'rpx', 'httpd', '-t', '-f', '/usr/local/apache2/conf/monarc/httpd.conf')
        self.rpx('up', '-d', '--wait', 'rpx')
        port = self.rpx('port', 'rpx', '443').stdout.strip().rsplit(':', 1)[1]
        http_port = self.rpx('port', 'rpx', '80').stdout.strip().rsplit(':', 1)[1]
        # A first installation can answer HTTP challenges before TLS is enabled.
        for pair in self.pairs:
            request = urllib.request.Request('http://127.0.0.1:' + http_port + '/.well-known/acme-challenge/probe',
                headers={'Host': pair['values']['monarc_ghcr_fo_domain']})
            with urllib.request.urlopen(request) as response:
                self.assertEqual(b'acme-webroot-ok', response.read())
        tls_path.write_text(tls_configuration)
        self.rpx('exec', '-T', 'rpx', 'httpd', '-t', '-f', '/usr/local/apache2/conf/monarc/httpd.conf')
        self.rpx('exec', '-T', 'rpx', 'httpd', '-k', 'graceful', '-f', '/usr/local/apache2/conf/monarc/httpd.conf')
        for pair in self.pairs:
            domain = pair['values']['monarc_ghcr_fo_domain']
            def https(path, payload=None):
                # Use the real TLS SNI name as well as Host; an IP-only TLS
                # connection is correctly rejected by recent Apache versions.
                arguments = ['curl', '--fail-with-body', '--silent', '--show-error',
                    '--insecure', '--noproxy', '*', '--resolve', domain + ':' + port + ':127.0.0.1']
                if payload is not None:
                    arguments += ['--header', 'Content-Type: application/json', '--data', json.dumps(payload)]
                return command(*arguments, 'https://' + domain + ':' + port + path).stdout
            request = urllib.request.Request('http://127.0.0.1:' + http_port + '/.well-known/acme-challenge/probe',
                                             headers={'Host': domain})
            with urllib.request.urlopen(request) as response:
                self.assertEqual(b'acme-webroot-ok', response.read())
            for prefix, marker in [('/', b'ClientApp'), ('/bo/', b'BackofficeApp')]:
                self.assertIn(marker.decode(), https(prefix))
                self.assertIn('languages', json.loads(https(prefix + 'api/config')))
                office = 'bo' if prefix == '/bo/' else 'fo'
                login = {'login': 'admin@admin.localhost',
                    'password': pair['values']['monarc_ghcr_' + office + '_admin_password']}
                self.assertTrue(json.loads(https(prefix + 'auth', login)).get('token'))
            self.assertIn(".setPrefix('monarc.bo')", https('/bo/js/BackofficeApp.js'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
