"""Render native installation configuration with Ansible, without remote hosts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def command(*args, env=None, check=True):
    result = subprocess.run(args, text=True, capture_output=True, env=env)
    if check and result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return result


class NativeConfigurationTest(unittest.TestCase):
    def test_backoffice_public_host_uses_alias_without_environment_suffix(self):
        with tempfile.TemporaryDirectory(prefix='monarc-native-') as name:
            directory = Path(name)
            environment = {**os.environ, 'ANSIBLE_LOCAL_TEMP': str(directory / 'tmp'),
                           'ANSIBLE_ROLES_PATH': str(ROOT / 'playbook')}
            for prefix in ['', 'stage']:
                with self.subTest(prefix=prefix):
                    destination = directory / 'local.php'
                    values = {'protocol': 'https', 'publicHost': 'monarc.example.test',
                              'bourlalias': 'bo', 'env_prefix': prefix,
                              'emailFrom': 'noreply@example.test', 'monarc_sql_password': 'test-only',
                              'ansible_python_interpreter': sys.executable,
                              'ansible_remote_tmp': str(directory / 'remote')}
                    play = [{'hosts': 'localhost', 'gather_facts': False, 'connection': 'local',
                             'vars': values, 'tasks': [{'ansible.builtin.template': {
                                 'src': str(ROOT / 'playbook/monarcbo/templates/local.php.j2'),
                                 'dest': str(destination)}}]}]
                    path = directory / 'render.json'
                    path.write_text(json.dumps(play))
                    command('ansible-playbook', '-i', 'localhost,', str(path), env=environment)
                    command('php', '-l', str(destination))
                    app = directory / 'app'
                    app.mkdir(exist_ok=True)
                    (app / 'package.json').write_text('{"version":"test"}')
                    result = command('php', '-r', '$config = require $argv[1]; echo $config["publicHost"];',
                                     str(destination), env={**environment, 'APP_DIR': str(app)})
                    self.assertEqual('https://monarc.example.test/bo', result.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
