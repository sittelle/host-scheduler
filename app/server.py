#!/usr/bin/env python3
import hmac
import json
import os
import secrets
import threading
import time
from collections import deque
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import scheduler

PASSWORD = os.environ.get('SCHEDULER_PASSWORD')
if PASSWORD is None:
    raise SystemExit('SCHEDULER_PASSWORD must be set')
LOGIN_TOKEN = secrets.token_urlsafe(32)
SESSION_TTL = 12 * 60 * 60
sessions = {}
sessions_lock = threading.Lock()
# One shared password protects all clients, so the limit is shared as well.
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW = 60
login_failures = deque()
login_lock = threading.Lock()
INDEX = Path(__file__).with_name('index.html').read_bytes()
LOGIN = Path(__file__).with_name('login.html').read_bytes()
SECURE_COOKIE = os.environ.get('SCHEDULER_SECURE_COOKIE', '').lower() == 'true'


def communicate(payload):
    try:
        return scheduler.request(payload)
    except (ValueError, OSError) as exc:
        return {'error': str(exc)}


def authenticate(password):
    now = time.monotonic()
    with login_lock:
        while login_failures and login_failures[0] <= now - LOGIN_WINDOW:
            login_failures.popleft()
        if len(login_failures) >= LOGIN_MAX_FAILURES:
            return 429
        if not isinstance(password, str) or not hmac.compare_digest(password.encode(), PASSWORD.encode()):
            login_failures.append(now)
            return 401
        login_failures.clear()
        return 200


def session_cookie(value, max_age):
    secure = '; Secure' if SECURE_COOKIE else ''
    return f'scheduler_session={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}{secure}'


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def respond(self, code, body, content_type='application/json; charset=utf-8', cookie=None):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if cookie:
            self.send_header('Set-Cookie', cookie)
        if code == 429:
            self.send_header('Retry-After', str(LOGIN_WINDOW))
        self.end_headers()
        self.wfile.write(body)

    def session(self):
        try:
            cookie = SimpleCookie(self.headers.get('Cookie', ''))
            value = cookie['scheduler_session'].value
        except (CookieError, KeyError):
            return None, None
        now = time.monotonic()
        with sessions_lock:
            entry = sessions.get(value)
            if entry and entry[1] > now:
                return value, entry[0]
            sessions.pop(value, None)
        return None, None

    def do_GET(self):
        path = urlsplit(self.path).path
        _, csrf = self.session()
        if path == '/' and not csrf:
            return self.respond(200, LOGIN.replace(b'__LOGIN_TOKEN__', LOGIN_TOKEN.encode()), 'text/html; charset=utf-8')
        if not csrf:
            return self.respond(401, b'{"error":"Sign-in required"}')
        if path == '/':
            return self.respond(200, INDEX.replace(b'__CSRF_TOKEN__', csrf.encode()), 'text/html; charset=utf-8')
        if path == '/api/system-time':
            try:
                return self.respond(200, json.dumps(scheduler.system_time()).encode())
            except (OSError, ValueError):
                return self.respond(503, b'{"error":"Host time zone unavailable"}')
        if path == '/api/schedule':
            result = communicate({'action': 'get'})
            return self.respond(400 if 'error' in result else 200, json.dumps(result).encode())
        if path == '/api/scheduler-status':
            result = communicate({'action': 'status'})
            return self.respond(400 if 'error' in result else 200, json.dumps(result).encode())
        if path == '/api/next-start':
            result = communicate({'action': 'next_start'})
            return self.respond(400 if 'error' in result else 200, json.dumps(result).encode())
        self.respond(404, b'Not found')

    def do_POST(self):
        path = urlsplit(self.path).path
        session_id, csrf = self.session()
        expected = LOGIN_TOKEN if path == '/api/login' else csrf
        supplied = self.headers.get('X-CSRF-Token', '')
        if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
            return self.respond(403, b'Forbidden')
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 16384:
                raise ValueError('Invalid request size')
            data = json.loads(self.rfile.read(length))
            if path == '/api/login':
                password = data.get('password')
                result = authenticate(password)
                if result == 429:
                    return self.respond(429, b'{"error":"Too many attempts. Try again later."}')
                if result != 200:
                    return self.respond(401, b'{"error":"Invalid password"}')
                session_id = secrets.token_urlsafe(32)
                csrf = secrets.token_urlsafe(32)
                now = time.monotonic()
                with sessions_lock:
                    for key in list(sessions):
                        if sessions[key][1] <= now:
                            del sessions[key]
                    sessions[session_id] = (csrf, now + SESSION_TTL)
                return self.respond(200, b'{"ok":true}', cookie=session_cookie(session_id, SESSION_TTL))
            if path == '/api/logout':
                with sessions_lock:
                    sessions.pop(session_id, None)
                return self.respond(200, b'{"ok":true}', cookie=session_cookie('', 0))
            if path == '/api/schedule':
                payload = {'action': 'save', 'schedule': data}
            elif path == '/api/shutdown':
                payload = {'action': 'shutdown', 'minutes': data['minutes']}
            elif path == '/api/shutdown-until-next-start':
                if data != {}:
                    raise ValueError('Invalid request')
                payload = {'action': 'shutdown_until_next_start'}
            elif path == '/api/shutdown-until':
                if set(data) != {'date', 'time'}:
                    raise ValueError('Invalid request')
                payload = {'action': 'shutdown_until', 'date': data['date'], 'time': data['time']}
            else:
                return self.respond(404, b'Not found')
            result = communicate(payload)
            self.respond(400 if 'error' in result else 200, json.dumps(result).encode())
        except (ValueError, KeyError, TypeError, AttributeError):
            self.respond(400, '{"error":"Invalid request"}'.encode())
        except OSError:
            self.respond(503, b'{"error":"Power helper unavailable"}')


if __name__ == '__main__':
    threading.Thread(target=scheduler.scheduler, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', 8080), Handler).serve_forever()
