import datetime as dt
import importlib.util
import os
import tempfile
import unittest
from zoneinfo import ZoneInfo
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('scheduler', 'app/scheduler.py')
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)


def schedule():
    return {'enabled': True, 'timezone': 'Europe/Berlin', 'days': [{'start': '06:00', 'end': '23:00'}, {'start': '06:00', 'end': '22:00'}] + [None] * 5}


class SchedulerTests(unittest.TestCase):
    def test_schedule_boundaries_and_next_start(self):
        data = s.validate(schedule())
        # Monday 06:00 Berlin in winter.
        running, wake = s.plan(data, dt.datetime(2026, 12, 7, 5, tzinfo=dt.timezone.utc))
        self.assertTrue(running)
        self.assertEqual(wake, int(dt.datetime(2026, 12, 8, 5, tzinfo=dt.timezone.utc).timestamp()))
        running, wake = s.plan(data, dt.datetime(2026, 12, 7, 22, tzinfo=dt.timezone.utc))
        self.assertFalse(running)
        self.assertEqual(wake, int(dt.datetime(2026, 12, 8, 5, tzinfo=dt.timezone.utc).timestamp()))

    def test_host_time_zone_overrides_saved_time_zone(self):
        data = schedule()
        moment = dt.datetime(2026, 12, 7, 5, 30, tzinfo=dt.timezone.utc)
        self.assertTrue(s.plan(data, moment)[0])  # Saved time zone: Berlin.
        self.assertFalse(s.plan(data, moment, ZoneInfo('Europe/London'))[0])

    def test_system_time_uses_host_time_zone(self):
        with patch.object(s, 'host_timezone', return_value=ZoneInfo('Europe/London')):
            displayed = s.system_time()['system_time']
        self.assertRegex(displayed, r'\b(?:GMT|BST) \(UTC[+-]\d{4}\)$')

    def test_dst_nonexistent_start_skipped(self):
        data = {'enabled': True, 'timezone': 'Europe/Berlin', 'days': [None] * 6 + [{'start': '02:30', 'end': '04:00'}]}
        _, wake = s.plan(data, dt.datetime(2026, 3, 29, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(wake, int(dt.datetime(2026, 4, 5, 0, 30, tzinfo=dt.timezone.utc).timestamp()))

    def test_invalid_schedules(self):
        for start, end in [('23:00', '06:00'), ('24:00', '23:00'), ('aa:bb', '23:00'), ('23:00', '24:15')]:
            data = schedule()
            data['days'][0] = {'start': start, 'end': end}
            with self.assertRaises(ValueError):
                s.validate(data)
        with self.assertRaises(ValueError):
            s.validate({'enabled': True, 'timezone': 'Europe/Berlin', 'days': [None] * 7})

    def test_end_at_midnight(self):
        data = schedule()
        data['days'][0] = {'start': '06:00', 'end': '24:00'}
        s.validate(data)
        zone = ZoneInfo('Europe/Berlin')
        self.assertTrue(s.plan(data, dt.datetime(2026, 12, 7, 23, 59, tzinfo=zone), zone)[0])
        self.assertFalse(s.plan(data, dt.datetime(2026, 12, 8, 0, 0, tzinfo=zone), zone)[0])

    def test_inheritance_metadata_validated_and_persisted(self):
        data = schedule()
        data['days'][1] = dict(data['days'][0])
        data['inherited'] = [False, True, False, True, True, True, True]
        with tempfile.TemporaryDirectory() as directory, patch.object(s, 'STATE', os.path.join(directory, 'schedule.json')):
            s.save(data)
            self.assertEqual(s.load(), data)
        for value in ([True] * 7, [False] * 6, [False, 'yes'] + [False] * 5):
            invalid = dict(data, inherited=value)
            with self.assertRaises(ValueError):
                s.validate(invalid)
        invalid = dict(data, days=schedule()['days'])
        with self.assertRaises(ValueError):
            s.validate(invalid)

    def test_persistence(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(s, 'STATE', os.path.join(directory, 'schedule.json')):
            self.assertFalse(s.load()['enabled'])
            s.save(schedule())
            self.assertEqual(s.load(), schedule())

    def test_rejects_bad_shutdown(self):
        for value in [-1, 10081, True, '30']:
            with self.assertRaises(ValueError):
                s.request({'action': 'shutdown', 'minutes': value})

    def test_temporary_shutdown_uses_next_saved_start(self):
        now = dt.datetime(2026, 12, 7, 12, tzinfo=dt.timezone.utc)
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return now
        with patch.object(s, 'load', return_value=schedule()), \
             patch.object(s, 'host_timezone', return_value=ZoneInfo('Europe/Berlin')), \
             patch.object(s.dt, 'datetime', Clock), patch.object(s, 'poweroff') as poweroff:
            self.assertEqual(s.request({'action': 'shutdown_until_next_start'}), {'ok': True})
            poweroff.assert_called_once_with(int(dt.datetime(2026, 12, 8, 5, tzinfo=dt.timezone.utc).timestamp()))

    def test_temporary_shutdown_requires_enabled_schedule_and_wake(self):
        data = schedule()
        data['enabled'] = False
        with patch.object(s, 'load', return_value=data), patch.object(s, 'poweroff') as poweroff:
            with self.assertRaisesRegex(ValueError, 'Enable'):
                s.request({'action': 'shutdown_until_next_start'})
            poweroff.assert_not_called()
        data['enabled'] = True
        with patch.object(s, 'load', return_value=data), patch.object(s, 'host_timezone', return_value=ZoneInfo('UTC')), \
             patch.object(s, 'plan', return_value=(False, None)), patch.object(s, 'poweroff') as poweroff:
            with self.assertRaisesRegex(ValueError, 'No upcoming'):
                s.request({'action': 'shutdown_until_next_start'})
            poweroff.assert_not_called()

    def test_next_start_uses_host_timezone_and_disabled_schedule(self):
        now = dt.datetime(2026, 12, 7, 12, tzinfo=dt.timezone.utc)
        data = schedule()
        self.assertEqual(s.next_start(data, now, ZoneInfo('Europe/Berlin')), {'date': '2026-12-08', 'time': '06:00'})
        data['enabled'] = False
        self.assertEqual(s.next_start(data, now, ZoneInfo('Europe/Berlin')), {'date': '', 'time': ''})

    def test_manual_wake_date_checks_timezone_range_and_dst(self):
        zone = ZoneInfo('Europe/Berlin')
        now = dt.datetime(2026, 3, 28, 12, tzinfo=dt.timezone.utc).timestamp()
        wake = s.wake_timestamp('2026-03-30', '06:15', now, zone)
        self.assertEqual(wake, int(dt.datetime(2026, 3, 30, 4, 15, tzinfo=dt.timezone.utc).timestamp()))
        autumn_now = dt.datetime(2026, 10, 24, 12, tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual(s.wake_timestamp('2026-10-25', '02:30', autumn_now, zone),
                         int(dt.datetime(2026, 10, 25, 0, 30, tzinfo=dt.timezone.utc).timestamp()))
        for date, clock in [('2026-03-29', '02:30'), ('2026-03-27', '12:00'), ('2026-04-20', '12:00'), ('2026-03-30', '24:00'), ('bad', '06:00')]:
            with self.subTest(date=date, clock=clock), self.assertRaises(ValueError):
                s.wake_timestamp(date, clock, now, zone)

    def test_manual_wake_request_never_powers_off_on_invalid_input(self):
        with patch.object(s, 'host_timezone', return_value=ZoneInfo('UTC')), patch.object(s, 'poweroff') as poweroff:
            with self.assertRaises(ValueError):
                s.request({'action': 'shutdown_until', 'date': '2000-01-01', 'time': '06:00'})
            poweroff.assert_not_called()
        with patch.object(s, 'host_timezone', return_value=ZoneInfo('UTC')), patch.object(s.time, 'time', return_value=0), patch.object(s, 'poweroff') as poweroff:
            self.assertEqual(s.request({'action': 'shutdown_until', 'date': '1970-01-02', 'time': '06:00'}), {'ok': True})
            poweroff.assert_called_once_with(108000)

    def test_manual_start_outside_waits_for_observed_window_to_end(self):
        monitor = s.ScheduleMonitor()
        data = schedule()
        zone = ZoneInfo('Europe/Berlin')
        def moment(hour):
            return dt.datetime(2026, 12, 7, hour, tzinfo=zone)
        with patch.object(s, 'poweroff') as poweroff:
            monitor.check(data, moment(2), zone)
            monitor.check(data, moment(5), zone)
            poweroff.assert_not_called()
            monitor.check(data, moment(6), zone)
            monitor.check(data, moment(22), zone)
            poweroff.assert_not_called()
            monitor.check(data, moment(23), zone)
            poweroff.assert_called_once_with(int(dt.datetime(2026, 12, 8, 6, tzinfo=zone).timestamp()))

    def test_restart_or_schedule_change_outside_does_not_shutdown(self):
        data = schedule()
        zone = ZoneInfo('Europe/Berlin')
        inside = dt.datetime(2026, 12, 7, 12, tzinfo=zone)
        outside = dt.datetime(2026, 12, 7, 23, tzinfo=zone)
        with patch.object(s, 'poweroff') as poweroff:
            s.ScheduleMonitor().check(data, outside, zone)
            monitor = s.ScheduleMonitor()
            monitor.check(data, inside, zone)
            changed = schedule()
            changed['days'][1]['end'] = '21:00'
            monitor.check(changed, outside, zone)
            poweroff.assert_not_called()

    def test_transient_shutdown_failure_retries_with_delay_and_limit(self):
        monitor = s.ScheduleMonitor()
        zone = ZoneInfo('Europe/Berlin')
        inside = dt.datetime(2026, 12, 7, 12, tzinfo=zone)
        outside = dt.datetime(2026, 12, 7, 23, tzinfo=zone)
        with patch.object(s, 'poweroff', side_effect=s.PowerError('timeout', retryable=True)) as poweroff, \
             patch.object(s.time, 'monotonic', return_value=100) as clock:
            monitor.check(schedule(), inside, zone)
            monitor.check(schedule(), outside, zone)
            self.assertIn('retry', monitor.status()['message'])
            monitor.check(schedule(), outside, zone)
            self.assertEqual(poweroff.call_count, 1)
            clock.return_value = 160
            monitor.check(schedule(), outside, zone)
            clock.return_value = 220
            monitor.check(schedule(), outside, zone)
            self.assertEqual(poweroff.call_count, 3)
            self.assertIn('paused', monitor.status()['message'])
            clock.return_value = 1000
            monitor.check(schedule(), outside, zone)
            self.assertEqual(poweroff.call_count, 3)

    def test_permanent_failure_stays_paused_across_windows(self):
        monitor = s.ScheduleMonitor()
        zone = ZoneInfo('Europe/Berlin')
        inside = dt.datetime(2026, 12, 7, 12, tzinfo=zone)
        outside = dt.datetime(2026, 12, 7, 23, tzinfo=zone)
        with patch.object(s, 'poweroff', side_effect=s.PowerError('denied')) as poweroff:
            monitor.check(schedule(), inside, zone)
            monitor.check(schedule(), outside, zone)
            self.assertIn('paused', monitor.status()['message'])
            monitor.check(schedule(), outside, zone)
            monitor.check(schedule(), dt.datetime(2026, 12, 8, 12, tzinfo=zone), zone)
            monitor.check(schedule(), dt.datetime(2026, 12, 8, 22, tzinfo=zone), zone)
            self.assertEqual(poweroff.call_count, 1)
            changed = schedule()
            changed['days'][1]['end'] = '21:00'
            monitor.check(changed, outside, zone)
            self.assertEqual(monitor.status()['message'], '')

    def test_successful_request_is_not_repeated(self):
        monitor = s.ScheduleMonitor()
        zone = ZoneInfo('Europe/Berlin')
        with patch.object(s, 'poweroff') as poweroff:
            monitor.check(schedule(), dt.datetime(2026, 12, 7, 12, tzinfo=zone), zone)
            monitor.check(schedule(), dt.datetime(2026, 12, 7, 23, tzinfo=zone), zone)
            monitor.check(schedule(), dt.datetime(2026, 12, 7, 23, 1, tzinfo=zone), zone)
            poweroff.assert_called_once()


if __name__ == '__main__':
    unittest.main()
