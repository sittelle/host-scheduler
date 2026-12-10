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
        with patch.object(web.scheduler, 'system_time', return_value={'system_time': 'Host time'}):
            code, _, body = self.request('GET', '/api/system-time', headers={'Cookie': cookie})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {'system_time': 'Host time'})
        with patch.object(web.scheduler, 'system_time', side_effect=OSError('unavailable')):
            self.assertEqual(self.request('GET', '/api/system-time', headers={'Cookie': cookie})[0], 503)
        self.assertEqual(self.request('POST', '/api/logout', '{}', {'Cookie': cookie})[0], 403)
        self.assertEqual(self.request('POST', '/api/logout', '{}', {'Cookie': cookie, 'X-CSRF-Token': csrf})[0], 200)
        self.assertEqual(self.request('GET', '/api/schedule', headers={'Cookie': cookie})[0], 401)

    def test_wrong_password_does_not_create_session(self):
        status, headers, _ = self.request('POST', '/api/login', json.dumps({'password': 'wrong'}), {'X-CSRF-Token': web.LOGIN_TOKEN})
        self.assertEqual(status, 401)
        self.assertNotIn('Set-Cookie', headers)


if __name__ == '__main__':
    unittest.main()
