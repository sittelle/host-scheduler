#!/usr/bin/env python3
"""Minimal power-operation broker. Socket access grants power control."""
import json
import os
import re
import socket
import stat
import subprocess
import time

SOCKET = '/run/power-helper/control.sock'
MAX_WAKE_SECONDS = 15 * 24 * 60 * 60


def diagnostic():
    results = {}
    try:
        rtc = subprocess.run(['/usr/sbin/rtcwake', '-d', '/dev/rtc0', '-m', 'show'], capture_output=True, text=True, timeout=5)
        results['rtc'] = 'ok' if rtc.returncode == 0 else 'unavailable'
    except (OSError, subprocess.SubprocessError):
        results['rtc'] = 'unavailable'
    try:
        query = subprocess.run(['/usr/bin/dbus-send', '--system', '--print-reply', '--dest=org.freedesktop.login1', '/org/freedesktop/login1', 'org.freedesktop.login1.Manager.CanPowerOff'], capture_output=True, text=True, timeout=5)
        if query.returncode != 0:
            results['poweroff'] = 'unavailable'
        else:
            matches = re.findall(r'\bstring "(yes|no|challenge|na)"', query.stdout)
            results['poweroff'] = matches[-1] if matches else 'unknown'
    except (OSError, subprocess.SubprocessError):
        results['poweroff'] = 'unavailable'
    return {'checks': results}


def execute(request):
    if request == {'action': 'status'}:
        return diagnostic()
    if not isinstance(request, dict) or set(request) != {'action', 'wake'} or request['action'] != 'poweroff':
        raise ValueError('Ungültige Aktion')
    wake = request['wake']
    if wake is not None:
        if type(wake) is not int or not int(time.time()) < wake <= int(time.time()) + MAX_WAKE_SECONDS:
            raise ValueError('Ungültiger Aufwachzeitpunkt')
        subprocess.run(['/usr/sbin/rtcwake', '-d', '/dev/rtc0', '-m', 'no', '-t', str(wake)], check=True, timeout=30)
    subprocess.run(['/usr/bin/dbus-send', '--system', '--print-reply', '--dest=org.freedesktop.login1', '/org/freedesktop/login1', 'org.freedesktop.login1.Manager.PowerOff', 'boolean:false'], check=True, timeout=30)
    return {'ok': True}


def handle(conn):
    with conn:
        conn.settimeout(3)
        try:
            data = b''
            while b'\n' not in data and len(data) <= 1024:
                chunk = conn.recv(1025 - len(data))
                if not chunk:
                    break
                data += chunk
            if len(data) > 1024 or not data.endswith(b'\n') or data.count(b'\n') != 1:
                raise ValueError('Ungültige Anfrage')
            result = execute(json.loads(data))
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print('Power request failed:', exc, flush=True)
            result = {'error': 'Herunterfahren oder RTC-Programmierung fehlgeschlagen'}
        try:
            conn.sendall(json.dumps(result).encode() + b'\n')
        except OSError:
            pass


def main():
    # Migrate the volume from earlier root-run images without following links.
    state = '/data/schedule.json'
    try:
        if stat.S_ISREG(os.lstat(state).st_mode):
            os.chown(state, 10001, 10001, follow_symlinks=False)
    except FileNotFoundError:
        pass
    os.chown('/data', 10001, 10001)
    directory = os.path.dirname(SOCKET)
    os.makedirs(directory, exist_ok=True)
    os.chown(directory, 0, 10001)
    os.chmod(directory, 0o750)
    if os.path.lexists(SOCKET):
        os.unlink(SOCKET)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(SOCKET)
        os.chown(SOCKET, 0, 10001)
        os.chmod(SOCKET, 0o660)
        server.listen(8)
        while True:
            conn, _ = server.accept()
            handle(conn)


if __name__ == '__main__':
    main()
