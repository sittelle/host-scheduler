#!/usr/bin/env python3
"""Minimal power-operation broker. Socket access grants power control."""
import json
import errno
import os
import re
import socket
import stat
import subprocess
import time

SOCKET = '/run/power-helper/control.sock'
HOST_CONTROL = '/run/host-control'
BACKEND = os.environ.get('SCHEDULER_SHUTDOWN_BACKEND', 'varlink')
MAX_WAKE_SECONDS = 15 * 24 * 60 * 60
MAX_VARLINK_RESPONSE = 65536
TRANSIENT_ERRNOS = {errno.EAGAIN, errno.ECONNREFUSED, errno.ECONNRESET, errno.ETIMEDOUT}


def retryable_error(exc):
    # Unknown errors, including access denials and command failures, are not
    # safely distinguishable from configuration failures.
    return isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) or (
        isinstance(exc, OSError) and exc.errno in TRANSIENT_ERRNOS
    )


def varlink_call(method, parameters):
    """Send one bounded Varlink request to the host's logind socket."""
    request = json.dumps({'method': method, 'parameters': parameters}).encode() + b'\0'
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(10)
        conn.connect(HOST_CONTROL)
        conn.sendall(request)
        data = bytearray()
        while b'\0' not in data and len(data) <= MAX_VARLINK_RESPONSE:
            chunk = conn.recv(min(4096, MAX_VARLINK_RESPONSE + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
    if len(data) > MAX_VARLINK_RESPONSE or not data.endswith(b'\0') or data.count(b'\0') != 1:
        raise ValueError('Incomplete or oversized logind response')
    response = json.loads(data[:-1])
    if not isinstance(response, dict):
        raise ValueError('Invalid logind response')
    if 'error' in response:
        raise ValueError('logind rejected the request: ' + str(response['error'])[:200])
    if not isinstance(response.get('parameters'), dict):
        raise ValueError('Invalid logind response')
    return response['parameters']


def check_backend():
    if BACKEND == 'varlink':
        try:
            response = varlink_call('org.varlink.service.GetInterfaceDescription', {'interface': 'io.systemd.Shutdown'})
        except ValueError as exc:
            raise ValueError('Host logind does not expose io.systemd.Shutdown (systemd 261 or a compatible backport is required): ' + str(exc)) from exc
        description = response.get('description')
        if not isinstance(description, str) or not re.search(r'\bmethod\s+PowerOff\s*\(', description):
            raise ValueError('Host logind does not expose io.systemd.Shutdown.PowerOff (systemd 261 or a compatible backport is required)')
    elif BACKEND == 'dbus':
        subprocess.run(['/usr/bin/dbus-send', '--system', '--print-reply', '--dest=org.freedesktop.login1', '/org/freedesktop/login1', 'org.freedesktop.DBus.Peer.Ping'], check=True, timeout=10, stdout=subprocess.DEVNULL)
    else:
        raise ValueError('Invalid shutdown backend')


def execute(request):
    if not isinstance(request, dict) or set(request) != {'action', 'wake'} or request['action'] != 'poweroff':
        raise ValueError('Invalid action')
    wake = request['wake']
    if wake is not None and (type(wake) is not int or not int(time.time()) < wake <= int(time.time()) + MAX_WAKE_SECONDS):
        raise ValueError('Invalid wake-up time')
    # Check the host connection before changing the RTC alarm.
    check_backend()
    if wake is not None:
        subprocess.run(['/usr/sbin/rtcwake', '-d', '/dev/rtc0', '-m', 'no', '-t', str(wake)], check=True, timeout=30)
    if BACKEND == 'varlink':
        varlink_call('io.systemd.Shutdown.PowerOff', {'skipInhibitors': False, 'allowInteractiveAuthentication': False})
    else:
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
                raise ValueError('Invalid request')
            result = execute(json.loads(data))
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print('Power request failed:', exc, flush=True)
            result = {'error': 'Shutdown or RTC alarm configuration failed; check helper logs',
                      'retryable': retryable_error(exc)}
        try:
            conn.sendall(json.dumps(result).encode() + b'\n')
        except OSError:
            pass


def main():
    try:
        check_backend()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        # Stay alive so Docker does not repeatedly restart and retry a broken
        # backend. Each subsequent explicit request checks the backend again.
        print(f'Shutdown backend unavailable: {exc}', flush=True)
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
