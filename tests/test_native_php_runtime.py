"""Opt-in Ubuntu 22.04 package upgrade checks, isolated from application servers."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
import urllib.request
import uuid

import yaml

from test_native_configuration import ROOT, command


@unittest.skipUnless(os.environ.get('MONARC_PHP_RUNTIME_TEST') == '1',
                     'Set MONARC_PHP_RUNTIME_TEST=1 for disposable Ubuntu package upgrade tests')
class PhpRuntimeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='monarc-php-runtime-',
            dir='/private/tmp' if Path('/private/tmp').exists() else None)
        cls.directory = Path(cls.temporary.name)
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.key = cls.directory / 'key.asc'
        supplied_key = os.environ.get('MONARC_PHP_REPOSITORY_KEY')
        if supplied_key:
            cls.key.write_bytes(Path(supplied_key).read_bytes())
        else:
            with urllib.request.urlopen('https://keyserver.ubuntu.com/pks/lookup?op=get&options=mr&search=0xB8DC7E53946656EFBCE4C1DD71DAEAAB4AD4CAB6', timeout=30) as response:
                cls.key.write_bytes(response.read())
        (cls.directory / 'Dockerfile').write_text('''FROM ubuntu:22.04
RUN printf '#!/bin/sh\\nexit 101\\n' > /usr/sbin/policy-rc.d \\
    && chmod 0755 /usr/sbin/policy-rc.d \\
    && apt-get update \\
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \\
       python3 python3-apt python3-software-properties gpg ca-certificates apache2 php-imagick php-apcu \\
    && rm -rf /var/lib/apt/lists/*
CMD ["sleep", "infinity"]
''')
        cls.image = 'monarc-php-runtime-test:' + uuid.uuid4().hex[:12]
        cls.addClassCleanup(lambda: subprocess.run(['docker', 'image', 'rm', cls.image], capture_output=True))
        command('docker', 'build', '-t', cls.image, str(cls.directory))
        all_tasks = yaml.safe_load((ROOT / 'playbook/monarcco/tasks/main.yaml').read_text())
        start = next(index for index, task in enumerate(all_tasks)
                     if task.get('name') == 'inspect installed PHP packages before upgrading')
        cls.tasks = all_tasks[start:]
        install = next(task for task in cls.tasks
                       if task.get('name') == 'install the latest patch of the selected PHP version')
        cls.php_packages = [re.sub(r'{{\s*monarc_php_version\s*}}', '8.4', pkg) for pkg in install['apt']['pkg']]

    def setUp(self):
        self.container = 'monarc-php-runtime-' + uuid.uuid4().hex[:12]
        self.addCleanup(lambda: subprocess.run(['docker', 'rm', '-f', self.container], capture_output=True))
        command('docker', 'run', '-d', '--name', self.container,
                '-v', f'{self.directory}:/fixtures:ro', self.image)
        self.exec('sh', '-ec', 'install -d -m 0755 /etc/apt/keyrings; '
                  'install -m 0644 /fixtures/key.asc /etc/apt/keyrings/ondrej-php.asc; '
                  'printf "%s\\n" "deb [signed-by=/etc/apt/keyrings/ondrej-php.asc] https://ppa.launchpadcontent.net/ondrej/php/ubuntu jammy main" > /etc/apt/sources.list.d/ondrej-php.list; '
                  'apt-get -o Acquire::Retries=0 -o Acquire::https::Timeout=30 -o APT::Update::Error-Mode=any update')
        self.play = self.directory / (self.container + '.json')
        self.play.write_text(json.dumps([{'hosts': 'all', 'gather_facts': False,
            'vars_files': [str(ROOT / 'playbook/monarcco/defaults/main.yaml')],
            'tasks': self.tasks, 'handlers': [{'name': 'restart apache',
                'ansible.builtin.debug': {'msg': 'Test container: services are not started'}}]}]))
        self.inventory = self.directory / (self.container + '-inventory.json')
        self.inventory.write_text(json.dumps({'all': {'hosts': {self.container: {
            'ansible_connection': 'community.docker.docker', 'ansible_python_interpreter': '/usr/bin/python3'}}}}))

    def exec(self, *args):
        return command('docker', 'exec', self.container, *args)

    def run_role(self, check=True):
        values = {'ansible_become': False, 'ansible_distribution_release': 'jammy'}
        return command('ansible-playbook', '-i', str(self.inventory), str(self.play),
            '-e', json.dumps(values), env={**os.environ, 'ANSIBLE_LOCAL_TEMP': str(self.directory / 'local')}, check=check)

    def packages(self):
        return set(self.exec('dpkg-query', '-W', '-f=${binary:Package} ${db:Status-Status}\n').stdout.splitlines())

    def assert_selected_runtime(self):
        runtime = self.exec('php', '-r', 'echo json_encode([PHP_VERSION_ID, array_filter(["imagick", "apcu", "gd", "intl", "pdo_mysql", "zip", "bcmath", "gettext", "mbstring"], fn($name) => !extension_loaded($name))]);')
        version, missing = json.loads(runtime.stdout)
        self.assertGreaterEqual(version, 80428)
        self.assertLess(version, 80500)
        self.assertFalse(missing)
        self.assertIn('Status: manual', self.exec('update-alternatives', '--query', 'php').stdout)
        self.assertIn('Value: /usr/bin/php8.4', self.exec('update-alternatives', '--query', 'php').stdout)
        self.assertIn('php8.4', self.exec('a2query', '-m', 'php8.4').stdout)
        packages = self.packages()
        self.assertNotIn('php-imagick installed', packages)
        self.assertNotIn('php-apcu installed', packages)
        self.assertIn('php8.4-apcu installed', packages)
        self.assertIn('php8.1-cli installed', packages)

    def test_existing_meta_packages_do_not_pull_php85(self):
        simulation = self.exec('apt-get', '-s', '--no-install-recommends', 'install', *self.php_packages).stdout
        self.assertIn('Inst php8.5-cli ', simulation, 'Baseline must reproduce PHP 8.5 being pulled in')
        self.run_role()
        self.assert_selected_runtime()
        self.assertFalse(any(line.startswith('php8.5-') and line.endswith(' installed') for line in self.packages()))
        repeat = self.run_role()
        self.assertRegex(repeat.stdout, r'changed=0\b')

    def test_maintainer_repository_installs_fixed_php_on_jammy(self):
        tasks = yaml.safe_load((ROOT / 'playbook/monarcco/tasks/main.yaml').read_text())
        repository = next(task for task in tasks if task.get('name') == 'configure the PHP package repository')
        play = json.loads(self.play.read_text())
        play[0]['tasks'].insert(0, repository)
        self.play.write_text(json.dumps(play))
        values = {'ansible_become': False, 'ansible_distribution': 'Ubuntu',
            'ansible_distribution_release': 'jammy', 'monarc_php_min_version_id': 80429,
            'monarc_php_apt_repository':
                'deb [signed-by=/usr/share/keyrings/debsuryorg-archive-keyring.gpg] '
                'https://packages.sury.org/php/ jammy main'}
        command('ansible-playbook', '-i', str(self.inventory), str(self.play),
            '-e', json.dumps(values), env={**os.environ, 'ANSIBLE_LOCAL_TEMP': str(self.directory / 'local')})
        self.assert_selected_runtime()
        self.assertGreaterEqual(int(self.exec('php', '-r', 'echo PHP_VERSION_ID;').stdout), 80429)
        self.exec('apache2ctl', 'configtest')
        self.exec('sh', '-ec', 'printf "%s" "<?php echo PHP_VERSION, chr(32), PHP_SAPI;" '
                  '> /var/www/html/php-runtime-check.php; apache2ctl -k start')
        response = self.exec('python3', '-c',
            'import urllib.request; print(urllib.request.urlopen('
            '"http://127.0.0.1/php-runtime-check.php").read().decode())').stdout.strip()
        version, sapi = response.split()
        self.assertEqual(self.exec('php', '-r', 'echo PHP_VERSION;').stdout.strip(), version)
        self.assertEqual('apache2handler', sapi)

    def test_already_installed_php85_is_retained_while_cli_selects_php84(self):
        self.exec('env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', '-y', '--no-install-recommends',
                  'install', *self.php_packages)
        self.assertGreaterEqual(int(self.exec('php', '-r', 'echo PHP_VERSION_ID;').stdout), 80500)
        self.assertIn('php8.5-cli installed', self.packages())
        self.run_role()
        self.assert_selected_runtime()
        self.assertIn('php8.5-cli installed', self.packages())

    def test_dependent_package_blocks_generic_package_removal(self):
        self.exec('sh', '-ec', '''version=$(dpkg-query -W -f='${Version}' php-imagick)
mkdir -p /tmp/consumer/DEBIAN
printf 'Package: monarc-test-consumer\nVersion: 1.0\nArchitecture: all\nMaintainer: Test <test@example.invalid>\nDescription: removal guard fixture\nDepends: php-imagick (= %s)\n' "$version" > /tmp/consumer/DEBIAN/control
dpkg-deb --build /tmp/consumer /tmp/consumer.deb
dpkg -i /tmp/consumer.deb
''')
        result = self.run_role(check=False)
        self.assertNotEqual(0, result.returncode)
        self.assertIn('would affect other packages', result.stdout)
        packages = self.packages()
        self.assertIn('monarc-test-consumer installed', packages)
        self.assertIn('php-imagick installed', packages)
        self.assertIn('php-apcu installed', packages)
        self.assertNotIn('php8.4-cli installed', packages)


if __name__ == '__main__':
    unittest.main(verbosity=2)
