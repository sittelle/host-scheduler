#!/usr/bin/env python3
"""Weekly power scheduling and narrowly defined power operations."""
import datetime as dt
import errno
import json
import os
import re
import socket
import tempfile
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

STATE = os.environ.get('SCHEDULER_STATE', '/data/schedule.json')
DEFAULT = {'enabled': False, 'timezone': 'Europe/Berlin', 'days': [None] * 7}
lock = threading.RLock()
MAX_SHUTDOWN_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 60
MAX_WAKE_SECONDS = 15 * 24 * 60 * 60
TRANSIENT_ERRNOS = {errno.EAGAIN, errno.ECONNREFUSED, errno.ECONNRESET, errno.ETIMEDOUT, errno.ENOENT}


class PowerError(ValueError):
    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def validate(data):
    if not isinstance(data, dict) or set(data) not in ({'enabled', 'timezone', 'days'}, {'enabled', 'timezone', 'days', 'inherited'}) or type(data['enabled']) is not bool:
        raise ValueError('Invalid settings')
    if not isinstance(data['timezone'], str) or len(data['timezone']) > 100:
        raise ValueError('Invalid time zone')
    try:
        ZoneInfo(data['timezone'])
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('Unknown time zone') from None
    if not isinstance(data['days'], list) or len(data['days']) != 7:
        raise ValueError('Seven days are required')
    if 'inherited' in data:
        inherited = data['inherited']
        if (not isinstance(inherited, list) or len(inherited) != 7
                or any(type(value) is not bool for value in inherited) or inherited[0]):
            raise ValueError('Invalid inherited days')
        if any(inherited[i] and data['days'][i] != data['days'][i - 1] for i in range(1, 7)):
            raise ValueError('Inherited day must match the preceding day')
    for day in data['days']:
        if day is None:
            continue
        if not isinstance(day, dict) or set(day) != {'start', 'end'}:
            raise ValueError('Invalid day')
        for field in ('start', 'end'):
            value = day[field]
            if not isinstance(value, str) or len(value) != 5 or value[2] != ':' or not (value[:2] + value[3:]).isascii() or not (value[:2] + value[3:]).isdigit():
                raise ValueError('Time must use HH:MM')
            if (int(value[:2]) > 23 and not (field == 'end' and value == '24:00')) or int(value[3:]) > 59:
                raise ValueError('Invalid time')
        if day['start'] >= day['end']:
            raise ValueError('End time must be after the start time on the same day')
    if data['enabled'] and not any(data['days']):
        raise ValueError('At least one active day is required')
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


def host_timezone():
    # Use the host's TZif file, including its daylight-saving transition rules.
    with open('/run/host-localtime', 'rb') as localtime:
        return ZoneInfo.from_file(localtime)


def system_time():
    now = dt.datetime.now(dt.timezone.utc).astimezone(host_timezone())
    return {'system_time': now.strftime('%d %b %Y, %H:%M:%S %Z (UTC%z)')}


def next_start(data, now, zone):
    if not data['enabled']:
        return {'date': '', 'time': ''}
    _, wake = plan(data, now, zone)
    if wake is None:
        return {'date': '', 'time': ''}
    local = dt.datetime.fromtimestamp(wake, zone)
    return {'date': local.strftime('%Y-%m-%d'), 'time': local.strftime('%H:%M')}


def wake_timestamp(date, clock, now, zone):
    if not isinstance(date, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', date):
        raise ValueError('Enter a valid wake-up date')
    if not isinstance(clock, str) or not re.fullmatch(r'[0-9]{2}:[0-9]{2}', clock):
        raise ValueError('Enter a valid wake-up time')
    try:
        local = dt.datetime.strptime(date + ' ' + clock, '%Y-%m-%d %H:%M').replace(tzinfo=zone)
    except ValueError:
        raise ValueError('Enter a valid wake-up date and time') from None
    utc = local.astimezone(dt.timezone.utc)
    if utc.astimezone(zone).replace(tzinfo=None) != local.replace(tzinfo=None):
        raise ValueError('This local time does not exist due to a clock change')
    wake = int(utc.timestamp())
    if not now < wake <= now + MAX_WAKE_SECONDS:
        raise ValueError('Wake-up must be in the future and within 15 days')
    return wake


def plan(data, now, zone=None):
    """Return (currently running, next start as UTC timestamp)."""
    zone = zone or ZoneInfo(data['timezone'])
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
        conn.settimeout(85)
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
            raise PowerError(response['error'], response.get('retryable') is True)
        return response


def poweroff(wake=None):
    response = helper_request({'action': 'poweroff', 'wake': wake})
    if response.get('ok') is not True:
        raise ValueError('Power helper returned an error')


def request(req):
    if not isinstance(req, dict):
        raise ValueError('Invalid request')
    action = req.get('action')
    with lock:
        if action == 'get' and set(req) == {'action'}:
            return {'schedule': load()}
        if action == 'status' and set(req) == {'action'}:
            return monitor.status()
        if action == 'next_start' and set(req) == {'action'}:
            return next_start(load(), dt.datetime.now(dt.timezone.utc), host_timezone())
        if action == 'save' and set(req) == {'action', 'schedule'}:
            save(req['schedule'])
            return {'ok': True}
        if action == 'shutdown' and set(req) == {'action', 'minutes'}:
            minutes = req['minutes']
            if type(minutes) is not int or not 0 <= minutes <= 10080:
                raise ValueError('Wake-up time must be between 0 and 10080 minutes')
            poweroff(int(time.time()) + minutes * 60 if minutes else None)
            return {'ok': True}
        if action == 'shutdown_until_next_start' and set(req) == {'action'}:
            data = load()
            if not data['enabled']:
                raise ValueError('Enable and save the weekly schedule first')
            _, wake = plan(data, dt.datetime.now(dt.timezone.utc), host_timezone())
            if wake is None:
                raise ValueError('No upcoming scheduled start is available')
            poweroff(wake)
            return {'ok': True}
        if action == 'shutdown_until' and set(req) == {'action', 'date', 'time'}:
            wake = wake_timestamp(req['date'], req['time'], time.time(), host_timezone())
            poweroff(wake)
            return {'ok': True}
    raise ValueError('Unknown action')


class ScheduleMonitor:
    """Only shut down after observing an active window in this process."""

    def __init__(self):
        self.settings = None
        self.armed = False
        self.blocked = False
        self.failures = 0
        self.retry_at = 0
        self.message = ''

    def status(self):
        return {'message': self.message}

    def check(self, data, now, zone):
        # A changed schedule starts a fresh observation, avoiding an unexpected
        # shutdown when a user edits or enables it outside an active window.
        if data != self.settings:
            self.settings = json.loads(json.dumps(data))
            self.armed = False
            self.blocked = False
            self.failures = 0
            self.retry_at = 0
            self.message = ''
        if not data['enabled']:
            return
        running, wake = plan(data, now, zone)
        if running:
            self.armed = True
            if not self.blocked:
                self.failures = 0
                self.retry_at = 0
                self.message = ''
        elif self.armed and wake and not self.blocked and time.monotonic() >= self.retry_at:
            try:
                poweroff(wake)
            except (ValueError, OSError) as exc:
                transient = (isinstance(exc, PowerError) and exc.retryable) or (
                    isinstance(exc, OSError) and (isinstance(exc, TimeoutError) or exc.errno in TRANSIENT_ERRNOS)
                )
                self.failures += 1
                self.blocked = not transient or self.failures >= MAX_SHUTDOWN_ATTEMPTS
                if self.blocked:
                    self.message = 'Automatic shutdown paused after an error. Check helper logs and restart the app or change the schedule.'
                else:
                    self.retry_at = time.monotonic() + RETRY_DELAY_SECONDS
                    self.message = 'Automatic shutdown failed temporarily; a retry is scheduled. Check helper logs.'
                print('Scheduler:', exc, self.message, flush=True)
            else:
                self.armed = False
                self.failures = 0
                self.message = ''


monitor = ScheduleMonitor()


def scheduler():
    while True:
        try:
            with lock:
                data = load()
                if data['enabled']:
                    monitor.check(data, dt.datetime.now(dt.timezone.utc), host_timezone())
                else:
                    monitor.check(data, dt.datetime.now(dt.timezone.utc), None)
        except (ValueError, OSError) as exc:
            print('Scheduler:', exc, flush=True)
        # Check more than once per minute so even a one-minute window can arm.
        time.sleep(15)
