import concurrent.futures
import http.client
import importlib.util
import json
import os
import re
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath('app'))
with patch.dict(os.environ, {'SCHEDULER_PASSWORD': 'x'}):
    spec = importlib.util.spec_from_file_location('webserver', 'app/server.py')
    web = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(web)


class AuthenticationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = web.ThreadingHTTPServer(('127.0.0.1', 0), web.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        with web.login_lock:
            web.login_failures.clear()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        result = response.status, dict(response.getheaders()), response.read().decode()
        conn.close()
        return result

    def test_password_form_session_csrf_logout(self):
        status, headers, login = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn('type="password"', login)
        self.assertNotIn('WWW-Authenticate', headers)
        token = re.search(r"const loginToken='([^']+)'", login).group(1)
        data = json.dumps({'password': 'x'})
        self.assertEqual(self.request('POST', '/api/login', data)[0], 403)
        status, headers, _ = self.request('POST', '/api/login', data, {'X-CSRF-Token': token})
        self.assertEqual(status, 200)
        cookie = headers['Set-Cookie'].split(';', 1)[0]
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertIn('SameSite=Strict', headers['Set-Cookie'])
        status, _, page = self.request('GET', '/', headers={'Cookie': cookie})
        self.assertEqual(status, 200)
        csrf = re.search(r"const token='([^']+)'", page).group(1)
        self.assertEqual(self.request('GET', '/api/scheduler-status')[0], 401)
        with patch.object(web, 'communicate', return_value={'message': 'Automatic shutdown paused'}) as communicate:
            code, _, body = self.request('GET', '/api/scheduler-status', headers={'Cookie': cookie})
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)['message'], 'Automatic shutdown paused')
            communicate.assert_called_once_with({'action': 'status'})
        self.assertIn('id="shutdown-until-next-start"', page)
        self.assertEqual(self.request('POST', '/api/shutdown-until-next-start', '{}', {'Cookie': cookie})[0], 403)
        manual = json.dumps({'date': '2026-12-12', 'time': '06:00'})
        self.assertEqual(self.request('POST', '/api/shutdown-until', manual, {'Cookie': cookie})[0], 403)
        with patch.object(web, 'communicate', return_value={'ok': True}) as communicate:
            code, _, _ = self.request('POST', '/api/shutdown-until', manual, {'Cookie': cookie, 'X-CSRF-Token': csrf})
            self.assertEqual(code, 200)
            communicate.assert_called_once_with({'action': 'shutdown_until', 'date': '2026-12-12', 'time': '06:00'})
        with patch.object(web, 'communicate', return_value={'ok': True}) as communicate:
            code, _, _ = self.request('POST', '/api/shutdown-until-next-start', '{}', {'Cookie': cookie, 'X-CSRF-Token': csrf})
            self.assertEqual(code, 200)
            communicate.assert_called_once_with({'action': 'shutdown_until_next_start'})
        with patch.object(web.scheduler, 'system_time', return_value={'system_time': 'Host time'}):
            code, _, body = self.request('GET', '/api/system-time', headers={'Cookie': cookie})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {'system_time': 'Host time'})
        with patch.object(web.scheduler, 'system_time', side_effect=OSError('unavailable')):
            self.assertEqual(self.request('GET', '/api/system-time', headers={'Cookie': cookie})[0], 503)
        self.assertEqual(self.request('POST', '/api/logout', '{}', {'Cookie': cookie})[0], 403)
        self.assertEqual(self.request('POST', '/api/logout', '{}', {'Cookie': cookie, 'X-CSRF-Token': csrf})[0], 200)
        self.assertEqual(self.request('GET', '/api/schedule', headers={'Cookie': cookie})[0], 401)

    def test_parallel_failed_logins_are_limited_globally(self):
        headers = {'X-CSRF-Token': web.LOGIN_TOKEN}
        wrong = json.dumps({'password': 'wrong'})
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.request('POST', '/api/login', wrong, headers)[0], range(8)))
        self.assertEqual(results.count(401), web.LOGIN_MAX_FAILURES)
        self.assertEqual(results.count(429), 8 - web.LOGIN_MAX_FAILURES)
        code, response_headers, _ = self.request('POST', '/api/login', json.dumps({'password': 'x'}), headers)
        self.assertEqual(code, 429)
        self.assertIn('Retry-After', response_headers)
        with web.login_lock:
            web.login_failures.clear()
        self.assertEqual(self.request('POST', '/api/login', json.dumps({'password': 'x'}), headers)[0], 200)

    def test_failure_window_expires_and_secure_cookie_is_supported(self):
        with patch.object(web, 'LOGIN_WINDOW', 60), patch.object(web.time, 'monotonic', side_effect=[100] * 5 + [101, 161]):
            for _ in range(5):
                self.assertEqual(web.authenticate('wrong'), 401)
            self.assertEqual(web.authenticate('x'), 429)
            self.assertEqual(web.authenticate('x'), 200)
        with patch.object(web, 'SECURE_COOKIE', True):
            self.assertIn('; Secure', web.session_cookie('test', 60))

    def test_wrong_password_does_not_create_session(self):
        status, headers, _ = self.request('POST', '/api/login', json.dumps({'password': 'wrong'}), {'X-CSRF-Token': web.LOGIN_TOKEN})
        self.assertEqual(status, 401)
        self.assertNotIn('Set-Cookie', headers)


if __name__ == '__main__':
    unittest.main()
