"""Runs without a monitor: python3 test_monitor_dusk.py"""
import contextlib, io, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
import monitor_dusk as d


class Fake(unittest.TestCase):
    def setUp(self):
        self.regs = dict(zip(d.GAINS, (100, 98, 96)))
        self.down = False
        d.time.sleep = lambda s: None
        d.monitor_ids = lambda: {'m': ('bus', b'')}
        d.query = lambda bus, code: (self.io(code), 100)
        d.send = lambda bus, code, v: self.io(code, v)
        self.file = Path(tempfile.mkdtemp()) / 'o.json'

    def io(self, code, v=None):
        if self.down:
            raise OSError('off')
        if v is not None:
            self.regs[code] = v
        return self.regs[code]

    def values(self):
        return list(self.regs.values())

    def test_restore_after_crash(self):
        self.assertTrue(d.Monitors(self.file).apply('m', (1, .5, .5)))
        self.assertEqual(self.values(), [100, 49, 48])
        self.assertTrue(d.Monitors(self.file).restore())
        self.assertEqual(self.values(), [100, 98, 96])
        self.assertEqual(d.load(self.file), {})

    def test_originals_kept_while_monitor_is_off(self):
        m = d.Monitors(self.file)
        m.apply('m', (1, .5, .5))
        self.down = True
        self.assertFalse(m.restore())
        self.assertIn('m', d.load(self.file))
        self.down = False
        self.assertTrue(m.restore())
        self.assertEqual(self.values(), [100, 98, 96])

    def test_fast_update_then_confirm(self):
        m = d.Monitors(self.file)
        m.apply('m', (1, .5, .5), confirm=False)
        self.regs[0x1A] = 7  # a lost write
        m.apply('m', (1, .5, .5))
        self.assertEqual(self.values(), [100, 49, 48])

    def test_unknown_monitor(self):
        self.assertFalse(d.Monitors(self.file).apply('gone', (1, .5, .5)))

    def test_uninstall_restores_first(self):
        home = Path(tempfile.mkdtemp())
        paths = dict(HOME=home, RUNTIME=home / 'run', PREVIEW=home / 'run/p.json', SYSTEM_FILES=(),
                     CONFIG=home / '.config/monitor-dusk/config.json', ORIGINALS=home / 'state/o.json')
        d.save(paths['CONFIG'], {})
        d.Monitors(paths['ORIGINALS']).apply('m', (1, .5, .5))
        with mock.patch.multiple(d, **paths, ask=lambda q, _: 'n' if 'anyway' in q else 'y'), \
                mock.patch.object(d.Monitors.__init__, '__defaults__', (paths['ORIGINALS'],)), \
                mock.patch.object(d.subprocess, 'run'), contextlib.redirect_stdout(io.StringIO()):
            self.down = True
            with self.assertRaises(SystemExit):
                d.uninstall()
            self.assertTrue(paths['CONFIG'].exists() and paths['ORIGINALS'].exists())
            self.down = False
            d.uninstall()
        self.assertEqual(self.values(), [100, 98, 96])
        self.assertFalse(paths['CONFIG'].exists() or paths['ORIGINALS'].exists())

    def test_brightness(self):
        self.regs[d.LIGHT] = 40
        d.set_light('bus', 150, 50)  # half of this monitor's own maximum
        self.assertEqual(self.regs[d.LIGHT], 75)
        self.assertEqual(self.values()[:3], [100, 98, 96])

    def test_brightness_lost_write(self):
        self.regs[d.LIGHT] = 40
        d.set_light('bus', 100, 70)
        self.regs[d.LIGHT] = 40  # as if it never arrived
        d.set_light('bus', 100, 70, confirm=True)
        self.assertEqual(self.regs[d.LIGHT], 70)

    def dimmed(self):
        self.regs[d.LIGHT] = 40
        m = d.Monitors(self.file)
        self.assertTrue(m.dim('m', .5, 1))
        self.assertEqual(self.regs[d.LIGHT], 20)
        return m

    def test_dim_and_return(self):
        m = self.dimmed()
        m.dim('m', .5, .5)
        self.assertEqual(self.regs[d.LIGHT], 30)
        m.dim('m', .5, 0)
        self.assertEqual(self.regs[d.LIGHT], 40)
        self.assertEqual(m.lights, {})

    def test_dim_survives_a_crash(self):
        self.dimmed()
        self.assertTrue(d.Monitors(self.file).restore())
        self.assertEqual(self.regs[d.LIGHT], 40)

    def test_dim_leaves_your_own_change_alone(self):
        m = self.dimmed()
        self.regs[d.LIGHT] = 33  # the monitor's buttons
        m.dim('m', .5, .5)
        self.assertEqual(self.regs[d.LIGHT], 33)
        m = d.Monitors(self.file)  # also after a restart
        m.restore()
        m.dim('m', .5, 1)
        self.assertEqual(self.regs[d.LIGHT], 33)
        m.dim('m', .5, 0)
        self.assertEqual(self.regs[d.LIGHT], 33)
        m.dim('m', .5, 1)  # the next evening
        self.assertEqual(self.regs[d.LIGHT], 16)

    def test_dim_waits_for_a_monitor_that_is_off(self):
        m = self.dimmed()
        self.down = True
        self.assertFalse(m.restore())
        self.down = False
        self.assertTrue(m.restore())
        self.assertEqual(self.regs[d.LIGHT], 40)

    def test_no_dimming_touches_nothing(self):
        self.down = True
        self.assertTrue(d.Monitors(self.file).dim('m', 0, 1))

    def test_outage_is_logged_once(self):
        m = d.Monitors(self.file)
        self.down, err, now = True, io.StringIO(), [0]
        with contextlib.redirect_stderr(err), mock.patch.object(d.time, 'monotonic', lambda: now[0]):
            tries = 0
            for now[0] in range(1, 601):
                before = m.retry.get('m')
                m.apply('m', (1, .5, .5))
                tries += m.retry.get('m') != before
            self.down, now[0] = False, 700
            self.assertTrue(m.apply('m', (1, .5, .5)))
        self.assertEqual(len(err.getvalue().splitlines()), 2)  # lost, back
        self.assertLess(tries, 14)

    def test_scroll(self):
        self.regs[d.LIGHT] = 40
        cfg = dict(monitors=[dict(id='m', name='M'), dict(id='unplugged', name='U')])
        d.nudge(cfg, 10)
        self.assertEqual(self.regs[d.LIGHT], 50)
        d.nudge(cfg, 90)
        self.assertEqual(self.regs[d.LIGHT], 100)

    def test_brightness_only_monitor(self):
        def query(bus, code):
            if code != d.LIGHT:
                raise OSError('control not supported')
            return 40, 100
        d.query = query
        d.monitor_ids = lambda: {'m': ('bus', bytes(128))}
        m = d.detect()[0]
        self.assertEqual((m['gains'], m['light']), (None, (40, 100)))


class Sun(unittest.TestCase):
    def night(self, lat, lon, *when):
        return d.is_night(datetime(*when, tzinfo=timezone.utc), dict(lat=lat, lon=lon))

    def test_places(self):
        self.assertFalse(self.night(51.5, -.13, 2026, 6, 21, 12))   # London noon
        self.assertTrue(self.night(51.5, -.13, 2026, 6, 21, 0))
        self.assertTrue(self.night(-33.87, 151.2, 2026, 6, 21, 12)) # Sydney evening
        self.assertFalse(self.night(69.65, 18.96, 2026, 6, 21, 23)) # Tromso midnight sun
        self.assertTrue(self.night(69.65, 18.96, 2026, 12, 21, 11)) # Tromso polar night

    def test_fade(self):
        cfg = d.DEFAULTS | dict(lat=41.02, lon=28.97, intensity=100)
        day = datetime(2026, 3, 20, tzinfo=timezone.utc)
        for first, start, end in ((12, 0, 1), (0, 1, 0)):  # sunset, sunrise
            s = [d.strength(cfg, day + timedelta(hours=first, minutes=m)) for m in range(720)]
            self.assertEqual((s[0], s[-1]), (start, end))
            self.assertEqual(sorted(s, reverse=start > end), s)
            self.assertEqual(sum(0 < x < 1 for x in s), 29)
        self.assertEqual(d.strength(cfg | dict(mode='on'), day.replace(hour=12)), 1)
        self.assertEqual(d.strength(cfg | dict(mode='off'), day), 0)
        self.assertIsNone(d.factors(cfg, day.replace(hour=12)))

    def test_city_table(self):
        name, lat, lon = d.cities()['America/New_York']
        self.assertEqual(name, 'New York')
        self.assertAlmostEqual(lat, 40.71, 1)
        self.assertAlmostEqual(lon, -74.0, 1)


if __name__ == '__main__':
    unittest.main()
