import importlib.util
import json
import socket
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('helper', 'helper/power_helper.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class HelperTests(unittest.TestCase):
    def test_rejects_arbitrary_requests(self):
        for request in [{'action': 'shell', 'wake': None}, {'action': 'poweroff', 'wake': None, 'cmd': 'id'}, {'action': 'poweroff', 'wake': True}, {'action': 'poweroff', 'wake': int(time.time()) - 1}, {'action': 'poweroff', 'wake': int(time.time()) + h.MAX_WAKE_SECONDS + 100}]:
            with self.subTest(request=request), self.assertRaises(ValueError), patch.object(h.subprocess, 'run') as run:
                h.execute(request)
                run.assert_not_called()

    def test_failed_rtc_prevents_shutdown(self):
        with patch.object(h.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'rtcwake')) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                h.execute({'action': 'poweroff', 'wake': int(time.time()) + 600})
            self.assertEqual(run.call_count, 1)

    def test_diagnostics_are_read_only_and_report_results(self):
        rtc = subprocess.CompletedProcess([], 0, stdout='', stderr='')
        power = subprocess.CompletedProcess([], 0, stdout='   string "yes"\n', stderr='')
        with patch.object(h.subprocess, 'run', side_effect=[rtc, power]) as run:
            self.assertEqual(h.execute({'action': 'status'}), {'checks': {'rtc': 'ok', 'poweroff': 'yes'}})
            self.assertEqual(run.call_args_list[0].args[0][-2:], ['-m', 'show'])
            self.assertIn('org.freedesktop.login1.Manager.CanPowerOff', run.call_args_list[1].args[0])

    def test_diagnostics_report_unavailable(self):
        with patch.object(h.subprocess, 'run', side_effect=OSError('unavailable')):
            self.assertEqual(h.execute({'action': 'status'}), {'checks': {'rtc': 'unavailable', 'poweroff': 'unavailable'}})

    def test_socket_executes_only_valid_request(self):
        client, server = socket.socketpair()
        with client, patch.object(h.subprocess, 'run') as run:
            thread = threading.Thread(target=h.handle, args=(server,))
            thread.start()
            client.sendall(b'{"action":"poweroff","wake":null}\n')
            self.assertEqual(json.loads(client.recv(1024)), {'ok': True})
            thread.join(2)
            self.assertEqual(run.call_count, 1)
            self.assertIn('org.freedesktop.login1.Manager.PowerOff', run.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
