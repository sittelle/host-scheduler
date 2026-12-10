#!/usr/bin/env python3
import base64
import hmac
import json
import os
import secrets
import threading
import subprocess
import scheduler
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

PASSWORD = os.environ.get('SCHEDULER_PASSWORD', '')
if len(PASSWORD) < 16:
    raise SystemExit('SCHEDULER_PASSWORD must contain at least 16 characters')
TOKEN = secrets.token_urlsafe(32)
INDEX = Path(__file__).with_name('index.html').read_bytes()


def communicate(payload):
    try:
        return scheduler.request(payload)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return {'error': str(exc)}


class Handler(BaseHTTPRequestHandler):
    def respond(self, code, body, content_type='application/json; charset=utf-8'):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        if code == 401:
            self.send_header('WWW-Authenticate', 'Basic realm="Host Scheduler", charset="UTF-8"')
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        try:
            scheme, value = self.headers.get('Authorization', '').split(' ', 1)
            userpass = base64.b64decode(value, validate=True).decode('utf-8')
            user, password = userpass.split(':', 1)
            return scheme.lower() == 'basic' and hmac.compare_digest(user, 'admin') and hmac.compare_digest(password.encode(), PASSWORD.encode())
        except (ValueError, UnicodeError):
            return False

    def do_GET(self):
        if not self.authorized():
            return self.respond(401, b'Unauthorized')
        path = urlsplit(self.path).path
        if path == '/':
            return self.respond(200, INDEX.replace(b'__CSRF_TOKEN__', TOKEN.encode()), 'text/html; charset=utf-8')
        if path == '/api/schedule':
            try:
                return self.respond(200, json.dumps(communicate({'action': 'get'})).encode())
            except (OSError, ValueError):
                return self.respond(503, b'{"error":"Host-Dienst nicht erreichbar"}')
        self.respond(404, b'Not found')

    def do_POST(self):
        if not self.authorized():
            return self.respond(401, b'Unauthorized')
        if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), TOKEN):
            return self.respond(403, b'Forbidden')
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 16384:
                raise ValueError('Ungültige Anfragegröße')
            data = json.loads(self.rfile.read(length))
            path = urlsplit(self.path).path
            if path == '/api/schedule':
                payload = {'action': 'save', 'schedule': data}
            elif path == '/api/shutdown':
                payload = {'action': 'shutdown', 'minutes': data['minutes']}
            else:
                return self.respond(404, b'Not found')
            result = communicate(payload)
            self.respond(400 if 'error' in result else 200, json.dumps(result).encode())
        except (ValueError, KeyError, TypeError):
            self.respond(400, '{"error":"Ungültige Anfrage"}'.encode())
        except OSError:
            self.respond(503, b'{"error":"Host-Dienst nicht erreichbar"}')


if __name__ == '__main__':
    threading.Thread(target=scheduler.scheduler, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', 8080), Handler).serve_forever()
