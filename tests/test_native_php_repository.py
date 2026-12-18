"""Exercise scoped PHP repository setup and proxies without changing system APT."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest

import yaml

from test_native_configuration import ROOT, command


class PhpRepositoryTest(unittest.TestCase):
    def test_scoped_key_proxy_forwarding_and_repository_selection(self):
        repository_task = next(task for task in yaml.safe_load(
            (ROOT / 'playbook/monarcco/tasks/main.yaml').read_text())
            if task.get('name') == 'configure the PHP package repository')
        requests = []

        class Proxy(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                content = b'public-key-fixture'
                self.send_response(200)
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        proxy_url = 'http://127.0.0.1:' + str(server.server_port)
        try:
            with tempfile.TemporaryDirectory(prefix='monarc-php-repository-') as name:
                directory = Path(name)
                keyrings = directory / 'keyrings'
                key = keyrings / 'ondrej-php.asc'
                old_key = directory / 'old-global-key.asc'
                result_file = directory / 'repository.jsonl'
                library = directory / 'library'
                library.mkdir()
                # Stub only APT mutations. Filesystem operations and downloads
                # through the recording proxy execute as real Ansible modules.
                (library / 'apt_repository.py').write_text('''from ansible.module_utils.basic import AnsibleModule
import json, os
from pathlib import Path
module = AnsibleModule(argument_spec={
    'repo': {'type': 'str'}, 'state': {'type': 'str'}, 'filename': {'type': 'str'},
    'update_cache': {'type': 'bool'}})
result = dict(module.params)
result.update({key: os.environ.get(key) for key in ['http_proxy', 'https_proxy', 'no_proxy']})
result['key_exists'] = Path(os.environ['MONARC_REPOSITORY_TEST_KEY']).exists()
result['old_key_exists'] = Path(os.environ['MONARC_REPOSITORY_TEST_OLD_KEY']).exists()
with open(os.environ['MONARC_REPOSITORY_TEST_RESULT'], 'a') as log:
    log.write(json.dumps(result) + '\\n')
module.exit_json(changed=False)
''')
                (library / 'apt.py').write_text('''from ansible.module_utils.basic import AnsibleModule
import json, os
module = AnsibleModule(argument_spec={'deb': {'type': 'str'}, 'state': {'type': 'str'}})
result = dict(module.params)
result.update({key: os.environ.get(key) for key in ['http_proxy', 'https_proxy', 'no_proxy']})
with open(os.environ['MONARC_REPOSITORY_TEST_RESULT'], 'a') as log:
    log.write(json.dumps(result) + '\\n')
module.exit_json(changed=False)
''')
                environment = {**os.environ, 'ANSIBLE_LOCAL_TEMP': str(directory / 'local'),
                               'ANSIBLE_LIBRARY': str(library),
                               'MONARC_REPOSITORY_TEST_RESULT': str(result_file),
                               'MONARC_REPOSITORY_TEST_KEY': str(key),
                               'MONARC_REPOSITORY_TEST_OLD_KEY': str(old_key)}
                for label, overrides, should_add, should_download in [
                    ('default scoped source', {'http_proxy': proxy_url, 'https_proxy': proxy_url,
                                              'ansible_env': {'http_proxy': 'http://unused.invalid:1'}}, True, True),
                    ('legacy inventory shorthand', {'monarc_php_apt_repository': 'ppa:ondrej/php',
                                                   'http_proxy': proxy_url, 'https_proxy': proxy_url}, True, True),
                    ('remote environment proxy', {'ansible_env': {'HTTP_PROXY': proxy_url,
                                                                 'HTTPS_PROXY': proxy_url}}, True, True),
                    ('custom repository', {'monarc_php_apt_repository': 'deb https://mirror.example.test/php jammy main',
                                          'http_proxy': proxy_url, 'https_proxy': proxy_url}, True, False),
                    ('maintainer repository', {'monarc_php_apt_repository':
                        'deb [signed-by=/usr/share/keyrings/debsuryorg-archive-keyring.gpg] '
                        'https://packages.sury.org/php/ jammy main',
                        'http_proxy': proxy_url, 'https_proxy': proxy_url}, True, False),
                    ('repository disabled', {'monarc_php_apt_repository': ''}, False, False),
                    ('other OS', {'ansible_distribution': 'Debian'}, False, False),
                ]:
                    with self.subTest(label=label):
                        key.unlink(missing_ok=True)
                        old_key.write_text('previous-key')
                        result_file.unlink(missing_ok=True)
                        requests.clear()
                        task = json.loads(json.dumps(repository_task))
                        task['become'] = False

                        def adapt_file_paths(tasks):
                            for item in tasks:
                                if 'block' in item:
                                    adapt_file_paths(item['block'])
                                for module in ['file', 'get_url']:
                                    if module not in item:
                                        continue
                                    params = item[module]
                                    params.pop('owner', None)
                                    params.pop('group', None)
                                    if module == 'get_url':
                                        params.update({'url': 'http://php-key.example.invalid/signing-key', 'dest': str(key)})
                                    elif params['path'] == '/etc/apt/keyrings':
                                        params['path'] = str(keyrings)
                                    else:
                                        params['path'] = str(old_key)

                        adapt_file_paths(task['block'])
                        values = {'ansible_distribution': 'Ubuntu', 'ansible_distribution_release': 'jammy',
                                  'ansible_env': {}, 'no_proxy': '',
                                  'ansible_python_interpreter': sys.executable,
                                  'ansible_remote_tmp': str(directory / 'remote'), **overrides}
                        play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                                 'vars_files': [str(ROOT / 'playbook/monarcco/defaults/main.yaml')],
                                 'tasks': [task]}]
                        path = directory / 'test.json'
                        path.write_text(json.dumps(play))
                        command('ansible-playbook', '-i', 'localhost,', str(path),
                                '-e', json.dumps(values), env=environment)
                        self.assertEqual(should_add, result_file.exists())
                        self.assertEqual(should_download, key.exists())
                        self.assertEqual(should_download, bool(requests))
                        self.assertEqual(not should_download, old_key.exists())
                        if should_download:
                            self.assertEqual(b'public-key-fixture', key.read_bytes())
                            self.assertEqual(['http://php-key.example.invalid/signing-key'], requests)
                            self.assertEqual(0o644, key.stat().st_mode & 0o777)
                            self.assertEqual(0o755, keyrings.stat().st_mode & 0o777)
                        if should_add:
                            calls = [json.loads(line) for line in result_file.read_text().splitlines()]
                            result = calls[-1]
                            self.assertEqual('present', result['state'])
                            self.assertEqual(proxy_url, result['http_proxy'])
                            self.assertEqual(proxy_url, result['https_proxy'])
                            self.assertEqual('', result['no_proxy'])
                            if should_download:
                                self.assertEqual('deb [signed-by=/etc/apt/keyrings/ondrej-php.asc] '
                                                 'https://ppa.launchpadcontent.net/ondrej/php/ubuntu jammy main', result['repo'])
                                self.assertEqual('ondrej-php', result['filename'])
                                self.assertTrue(result['key_exists'])
                                self.assertTrue(result['old_key_exists'])
                                self.assertEqual(8, len(calls[:-1]))
                                self.assertTrue(all(call['state'] == 'absent' and not call['update_cache'] for call in calls[:-1]))
                            else:
                                if label == 'maintainer repository':
                                    self.assertEqual(2, len(calls))
                                    self.assertEqual('https://packages.sury.org/debsuryorg-archive-keyring.deb',
                                                     calls[0]['deb'])
                                    self.assertEqual('present', calls[0]['state'])
                                    self.assertEqual(proxy_url, calls[0]['https_proxy'])
                                    self.assertEqual(proxy_url, calls[0]['http_proxy'])
                                else:
                                    self.assertEqual(1, len(calls))
                                self.assertIsNone(result['filename'])
        finally:
            server.shutdown()
            server.server_close()
            worker.join()


if __name__ == '__main__':
    unittest.main(verbosity=2)
