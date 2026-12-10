#!/usr/bin/env python3
"""Weekly power scheduling and narrowly defined power operations."""
import datetime as dt
import json
import os
import socket
import tempfile
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

STATE = os.environ.get('SCHEDULER_STATE', '/data/schedule.json')
DEFAULT = {'enabled': False, 'timezone': 'Europe/Berlin', 'days': [None] * 7}
lock = threading.RLock()


def validate(data):
    if not isinstance(data, dict) or set(data) != {'enabled', 'timezone', 'days'} or type(data['enabled']) is not bool:
        raise ValueError('Ungültige Einstellungen')
    if not isinstance(data['timezone'], str) or len(data['timezone']) > 100:
        raise ValueError('Ungültige Zeitzone')
    try:
        ZoneInfo(data['timezone'])
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('Unbekannte Zeitzone') from None
    if not isinstance(data['days'], list) or len(data['days']) != 7:
        raise ValueError('Sieben Wochentage erforderlich')
    for day in data['days']:
        if day is None:
            continue
        if not isinstance(day, dict) or set(day) != {'start', 'end'}:
            raise ValueError('Ungültiger Tag')
        for value in (day['start'], day['end']):
            if not isinstance(value, str) or len(value) != 5 or value[2] != ':' or not (value[:2] + value[3:]).isascii() or not (value[:2] + value[3:]).isdigit():
                raise ValueError('Uhrzeit muss HH:MM sein')
            if int(value[:2]) > 23 or int(value[3:]) > 59:
                raise ValueError('Ungültige Uhrzeit')
        if day['start'] >= day['end']:
            raise ValueError('Ende muss am selben Tag nach dem Beginn liegen')
    if data['enabled'] and not any(data['days']):
        raise ValueError('Mindestens ein aktiver Tag erforderlich')
    return data


def load():
    try:
        with open(STATE, encoding='utf-8') as f:
            return validate(json.load(f))
    except FileNotFoundError:
        return DEFAULT.copy()


def save(data):
    validate(data)
    os.makedirs(os.path.dirname(STATE), mode=0o700, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=os.path.dirname(STATE))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path, STATE)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def plan(data, now):
    """Return (currently running, next start as UTC timestamp)."""
    zone = ZoneInfo(data['timezone'])
    local = now.astimezone(zone)
    today = local.date()
    day = data['days'][local.weekday()]
    current = local.strftime('%H:%M')
    running = day is not None and day['start'] <= current < day['end']
    for offset in range(8):
        date = today + dt.timedelta(days=offset)
        entry = data['days'][date.weekday()]
        if entry:
            hour, minute = map(int, entry['start'].split(':'))
            candidate = dt.datetime.combine(date, dt.time(hour, minute), zone)
            # Reject nonexistent local times during the spring DST transition.
            if candidate.astimezone(dt.timezone.utc).astimezone(zone).replace(tzinfo=None) != candidate.replace(tzinfo=None):
                continue
            if candidate.timestamp() > now.timestamp():
                return running, int(candidate.timestamp())
    return running, None


def helper_request(payload):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(70)
        conn.connect('/run/power-helper/control.sock')
        conn.sendall(json.dumps(payload).encode() + b'\n')
        data = b''
        while b'\n' not in data and len(data) <= 4096:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
        response = json.loads(data)
        if response.get('error'):
            raise ValueError(response['error'])
        return response


def poweroff(wake=None):
    response = helper_request({'action': 'poweroff', 'wake': wake})
    if response.get('ok') is not True:
        raise ValueError('Power-Helfer meldet einen Fehler')


def request(req):
    if not isinstance(req, dict):
        raise ValueError('Ungültige Anfrage')
    action = req.get('action')
    with lock:
        if action == 'get' and set(req) == {'action'}:
            return {'schedule': load()}
        if action == 'save' and set(req) == {'action', 'schedule'}:
            save(req['schedule'])
            return {'ok': True}
        if action == 'shutdown' and set(req) == {'action', 'minutes'}:
            minutes = req['minutes']
            if type(minutes) is not int or not 0 <= minutes <= 10080:
                raise ValueError('Aufwachzeit muss zwischen 0 und 10080 Minuten liegen')
            poweroff(int(time.time()) + minutes * 60 if minutes else None)
            return {'ok': True}
    raise ValueError('Unbekannte Aktion')


def scheduler():
    while True:
        try:
            with lock:
                data = load()
                if data['enabled']:
                    running, wake = plan(data, dt.datetime.now(dt.timezone.utc))
                    if not running and wake:
                        poweroff(wake)
        except (ValueError, OSError) as exc:
            print('Scheduler:', exc, flush=True)
        time.sleep(60)
