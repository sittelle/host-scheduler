import importlib.util
import errno
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('helper', 'helper/power_helper.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class HelperTests(unittest.TestCase):
    def test_error_classification_is_conservative(self):
        self.assertTrue(h.retryable_error(TimeoutError()))
        self.assertTrue(h.retryable_error(OSError(errno.ECONNREFUSED, 'refused')))
        self.assertFalse(h.retryable_error(PermissionError(errno.EACCES, 'denied')))
        self.assertFalse(h.retryable_error(subprocess.CalledProcessError(1, 'dbus-send')))
        self.assertFalse(h.retryable_error(ValueError('unknown')))

    def test_error_response_exposes_retry_classification(self):
        for error, retryable in [(PermissionError(errno.EACCES, 'denied'), False), (TimeoutError(), True)]:
            client, server = socket.socketpair()
            with client, patch.object(h, 'execute', side_effect=error):
                thread = threading.Thread(target=h.handle, args=(server,))
                thread.start()
                client.sendall(b'{"action":"poweroff","wake":null}\n')
                self.assertEqual(json.loads(client.recv(1024))['retryable'], retryable)
                thread.join(2)

    def test_unavailable_backend_does_not_restart_helper(self):
        # Stop just before opening the server socket, after startup setup.
        with patch.object(h, 'check_backend', side_effect=PermissionError('denied')), \
             patch.object(h.os, 'lstat', side_effect=FileNotFoundError), \
             patch.object(h.os, 'chown'), patch.object(h.os, 'chmod'), \
             patch.object(h.os, 'makedirs'), patch.object(h.os.path, 'lexists', return_value=False), \
             patch.object(h.socket, 'socket', side_effect=RuntimeError('socket reached')):
            with self.assertRaisesRegex(RuntimeError, 'socket reached'):
                h.main()

    def test_rejects_arbitrary_requests(self):
        for request in [{'action': 'status'}, {'action': 'shell', 'wake': None}, {'action': 'poweroff', 'wake': None, 'cmd': 'id'}, {'action': 'poweroff', 'wake': True}, {'action': 'poweroff', 'wake': int(time.time()) - 1}, {'action': 'poweroff', 'wake': int(time.time()) + h.MAX_WAKE_SECONDS + 100}]:
            with self.subTest(request=request), self.assertRaises(ValueError), patch.object(h, 'check_backend') as check, patch.object(h.subprocess, 'run') as run:
                h.execute(request)
                check.assert_not_called()
                run.assert_not_called()

    def test_failed_rtc_prevents_shutdown(self):
        with patch.object(h, 'BACKEND', 'varlink'), patch.object(h, 'check_backend'), patch.object(h, 'varlink_call') as call, patch.object(h.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'rtcwake')) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                h.execute({'action': 'poweroff', 'wake': int(time.time()) + 600})
            self.assertEqual(run.call_count, 1)
            call.assert_not_called()

    def test_backend_failure_does_not_change_alarm_or_shutdown(self):
        with patch.object(h, 'check_backend', side_effect=ValueError('not available')), patch.object(h.subprocess, 'run') as run, patch.object(h, 'varlink_call') as call:
            with self.assertRaises(ValueError):
                h.execute({'action': 'poweroff', 'wake': int(time.time()) + 600})
            run.assert_not_called()
            call.assert_not_called()

    def test_varlink_poweroff_protocol_and_inhibitors(self):
        with tempfile.TemporaryDirectory() as directory:
            address = os.path.join(directory, 'logind.sock')
            server = socket.socket(socket.AF_UNIX)
            server.bind(address)
            server.listen(2)
            requests = []
            def serve():
                with server:
                    for response in ({'parameters': {'description': 'interface io.systemd.Shutdown\nmethod PowerOff() -> ()'}}, {'parameters': {}}):
                        with server.accept()[0] as conn:
                            data = b''
                            while not data.endswith(b'\0'):
                                data += conn.recv(4096)
                            requests.append(json.loads(data[:-1]))
                            conn.sendall(json.dumps(response).encode() + b'\0')
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            with patch.object(h, 'HOST_CONTROL', address), patch.object(h, 'BACKEND', 'varlink'), patch.object(h.subprocess, 'run') as run:
                self.assertEqual(h.execute({'action': 'poweroff', 'wake': None}), {'ok': True})
                run.assert_not_called()
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(requests[0]['method'], 'org.varlink.service.GetInterfaceDescription')
            self.assertEqual(requests[1], {'method': 'io.systemd.Shutdown.PowerOff', 'parameters': {'skipInhibitors': False, 'allowInteractiveAuthentication': False}})

    def test_varlink_errors_and_incomplete_replies_are_rejected(self):
        for reply in (b'{"error":"org.varlink.service.InterfaceNotFound"}\0', b'{"parameters":{}}', b'not-json\0'):
            with self.subTest(reply=reply), tempfile.TemporaryDirectory() as directory:
                address = os.path.join(directory, 'socket')
                server = socket.socket(socket.AF_UNIX)
                server.bind(address)
                server.listen(1)
                def serve():
                    with server, server.accept()[0] as conn:
                        conn.recv(4096)
                        conn.sendall(reply)
                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                with patch.object(h, 'HOST_CONTROL', address), self.assertRaises(ValueError):
                    h.varlink_call('org.varlink.service.GetInfo', {})
                thread.join(2)

    def test_startup_rejects_unknown_or_missing_shutdown_interface(self):
        with patch.object(h, 'BACKEND', 'unknown'), self.assertRaises(ValueError):
            h.check_backend()
        with patch.object(h, 'BACKEND', 'varlink'), patch.object(h, 'varlink_call', return_value={'description': 'interface io.systemd.Shutdown'}), self.assertRaisesRegex(ValueError, 'systemd 261'):
            h.check_backend()
        with patch.object(h, 'BACKEND', 'varlink'), patch.object(h, 'varlink_call', side_effect=ValueError('org.varlink.service.InterfaceNotFound')), self.assertRaisesRegex(ValueError, 'systemd 261'):
            h.check_backend()

    def test_explicit_dbus_fallback_uses_ping_then_poweroff(self):
        with patch.object(h, 'BACKEND', 'dbus'), patch.object(h.subprocess, 'run') as run, patch.object(h, 'varlink_call') as call:
            self.assertEqual(h.execute({'action': 'poweroff', 'wake': None}), {'ok': True})
            self.assertEqual(run.call_count, 2)
            self.assertIn('org.freedesktop.DBus.Peer.Ping', run.call_args_list[0].args[0])
            self.assertIn('org.freedesktop.login1.Manager.PowerOff', run.call_args_list[1].args[0])
            call.assert_not_called()

    def test_socket_executes_only_valid_request(self):
        client, server = socket.socketpair()
        with client, patch.object(h, 'execute', return_value={'ok': True}) as execute:
            thread = threading.Thread(target=h.handle, args=(server,))
            thread.start()
            client.sendall(b'{"action":"poweroff","wake":null}\n')
            self.assertEqual(json.loads(client.recv(1024)), {'ok': True})
            thread.join(2)
            execute.assert_called_once_with({'action': 'poweroff', 'wake': None})


if __name__ == '__main__':
    unittest.main()
