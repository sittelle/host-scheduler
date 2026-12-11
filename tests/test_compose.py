import json
import os
import subprocess
import tempfile
from pathlib import Path
import unittest


def config(*files):
    env = os.environ.copy()
    env['SCHEDULER_PASSWORD'] = 'test'
    command = ['docker', 'compose', '--project-name', 'host-scheduler-test']
    for file in files:
        command.extend(['-f', file])
    return json.loads(subprocess.check_output(command + ['config', '--format', 'json'], env=env))


class ComposeSecurityTests(unittest.TestCase):
    def test_default_and_explicit_fallback_are_scoped_to_helper(self):
        default = config('compose.yaml')['services']
        contents = Path('compose.yaml').read_text()
        default_source = '        source: /run/systemd/io.systemd.Login  # Default: systemd 261+'
        self.assertEqual(contents.count(default_source), 1)
        self.assertEqual(contents.count('# Fallback: '), 5)
        contents = contents.replace(default_source, '        # ' + default_source.strip())
        contents = contents.replace('# Fallback: ', '')
        with tempfile.TemporaryDirectory() as directory:
            fallback_file = Path(directory) / 'compose.yaml'
            fallback_file.write_text(contents)
            fallback = config(str(fallback_file))['services']
        helper = default['power-helper']
        host_mount = next(v for v in helper['volumes'] if v['target'] == '/run/host-control')
        self.assertEqual(host_mount['source'], '/run/systemd/io.systemd.Login')
        self.assertTrue(host_mount['read_only'])
        self.assertFalse(host_mount['bind']['create_host_path'])
        self.assertNotIn('apparmor=unconfined', helper['security_opt'])
        relaxed = fallback['power-helper']
        host_mount = next(v for v in relaxed['volumes'] if v['target'] == '/run/host-control')
        self.assertEqual(host_mount['source'], '/run/dbus/system_bus_socket')
        self.assertTrue(host_mount['read_only'])
        self.assertFalse(host_mount['bind']['create_host_path'])
        self.assertIn('apparmor=unconfined', relaxed['security_opt'])
        self.assertIn('no-new-privileges:true', relaxed['security_opt'])
        self.assertEqual(relaxed['environment']['SCHEDULER_SHUTDOWN_BACKEND'], 'dbus')
        self.assertEqual(relaxed['environment']['DBUS_SYSTEM_BUS_ADDRESS'], 'unix:path=/run/host-control')
        self.assertNotIn('apparmor=unconfined', fallback['scheduler']['security_opt'])
        self.assertEqual(fallback['scheduler'], default['scheduler'])


if __name__ == '__main__':
    unittest.main()
