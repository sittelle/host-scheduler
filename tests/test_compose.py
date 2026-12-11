import copy
import json
import os
import subprocess
import unittest


def config(*files):
    env = os.environ.copy()
    env['SCHEDULER_PASSWORD'] = 'test'
    command = ['docker', 'compose']
    for file in files:
        command.extend(['-f', file])
    return json.loads(subprocess.check_output(command + ['config', '--format', 'json'], env=env))


class ComposeSecurityTests(unittest.TestCase):
    def test_default_and_explicit_fallback_are_scoped_to_helper(self):
        default = config('compose.yaml')['services']
        fallback = config('compose.apparmor-fallback.yaml')['services']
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
        self.assertEqual(relaxed['mem_limit'], helper['mem_limit'])
        self.assertEqual(relaxed['pids_limit'], helper['pids_limit'])
        self.assertEqual(relaxed['cap_drop'], helper['cap_drop'])
        self.assertEqual(relaxed['cap_add'], helper['cap_add'])
        self.assertEqual(relaxed['devices'], helper['devices'])
        self.assertEqual(relaxed['network_mode'], helper['network_mode'])
        self.assertEqual(relaxed['read_only'], helper['read_only'])
        comparable = copy.deepcopy(relaxed)
        del comparable['environment']
        comparable['security_opt'].remove('apparmor=unconfined')
        next(v for v in comparable['volumes'] if v['target'] == '/run/host-control')['source'] = '/run/systemd/io.systemd.Login'
        self.assertEqual(comparable, helper)
        self.assertNotIn('apparmor=unconfined', fallback['scheduler']['security_opt'])
        self.assertEqual(fallback['scheduler'], default['scheduler'])


if __name__ == '__main__':
    unittest.main()
