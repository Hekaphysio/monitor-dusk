#!/usr/bin/env python3
"""monitor-dusk: a night light that uses the monitor's own colour controls (DDC/CI)."""
import fcntl, hashlib, json, os, queue, re, signal, subprocess, sys, threading, time
from datetime import datetime, timedelta, timezone
from functools import reduce
from math import asin, cos, degrees, pi, radians, sin
from operator import xor
from pathlib import Path

APP = 'monitor-dusk'
HOME = Path.home()
CONFIG = Path(os.environ.get('XDG_CONFIG_HOME') or HOME / '.config') / APP / 'config.json'
ORIGINALS = Path(os.environ.get('XDG_STATE_HOME') or HOME / '.local/state') / APP / 'originals.json'
RUNTIME = Path(os.environ.get('XDG_RUNTIME_DIR') or ORIGINALS.parent)
PREVIEW = RUNTIME / (APP + '-preview.json')
DEFAULTS = dict(city='', lat=0.0, lon=0.0, mode='auto', intensity=40, warmth=50, dim=0, monitors=[], icon=True)
SYSTEM_FILES = ('/etc/udev/rules.d/60-monitor-dusk.rules', '/etc/modules-load.d/monitor-dusk.conf')
GAINS = (0x16, 0x18, 0x1A)  # VCP codes: red, green, blue
LIGHT = 0x10  # VCP code: backlight brightness
FADE = 30  # minutes


def load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp%d' % os.getpid())
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)


def lock(name=APP):
    RUNTIME.mkdir(parents=True, exist_ok=True)
    f = open(RUNTIME / (name + '.lock'), 'a')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return None
    return f


# --- place and sun ---------------------------------------------------------

def cities():
    """{timezone: (city, lat, lon)} from the system's own timezone table."""
    def angle(s):
        d = 2 if len(s) in (5, 7) else 3
        v = int(s[1:1 + d]) + int(s[1 + d:3 + d]) / 60 + int(s[3 + d:] or 0) / 3600
        return -v if s[0] == '-' else v
    found = {}
    for name in ('zone.tab', 'zone1970.tab'):
        try:
            lines = (Path('/usr/share/zoneinfo') / name).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            if line and line[0] != '#':
                pos, tz = line.split('\t')[1:3]
                lat, lon = re.fullmatch(r'([+-]\d+)([+-]\d+)', pos).groups()
                found[tz] = (tz.split('/')[-1].replace('_', ' '), angle(lat), angle(lon))
        break
    return found


def system_zone():
    return os.path.realpath('/etc/localtime').split('zoneinfo/')[-1]


def elevation(when, lat, lon):
    """Sun height in degrees (NOAA approximation)."""
    t = when.astimezone(timezone.utc)
    mins = t.hour * 60 + t.minute + t.second / 60
    g = 2 * pi / 365 * (t.timetuple().tm_yday - 1 + (mins / 60 - 12) / 24)
    eq = 229.18 * (.000075 + .001868 * cos(g) - .032077 * sin(g) - .014615 * cos(2 * g) - .040849 * sin(2 * g))
    dec = (.006918 - .399912 * cos(g) + .070257 * sin(g) - .006758 * cos(2 * g) + .000907 * sin(2 * g)
           - .002697 * cos(3 * g) + .00148 * sin(3 * g))
    hour = radians((mins + eq + 4 * lon) / 4 - 180)
    la = radians(lat)
    return degrees(asin(max(-1, min(1, sin(la) * sin(dec) + cos(la) * cos(dec) * cos(hour)))))


def is_night(when, cfg):
    return elevation(when, cfg['lat'], cfg['lon']) < -.833


def next_change(cfg):
    now = datetime.now().astimezone()
    start = is_night(now, cfg)
    for m in range(1, 1441):
        if is_night(now + timedelta(minutes=m), cfg) != start:
            return ('Sunrise ' if start else 'Sunset ') + (now + timedelta(minutes=m)).strftime('%H:%M')
    return 'No sunrise today' if start else 'No sunset today'


def strength(cfg, when):
    """How much of the night applies, 0 to 1. It fades in from sunset and out from sunrise."""
    if cfg['mode'] != 'auto':
        return int(cfg['mode'] == 'on')
    def night(m):
        return is_night(when - timedelta(minutes=m), cfg)
    if night(0) == night(FADE):
        return int(night(0))
    return sum(map(night, range(FADE))) / FADE


def factors(cfg, when):
    """Red/green/blue multipliers, or None for the monitor's normal colours."""
    s, w = strength(cfg, when) * cfg['intensity'] / 100, cfg['warmth'] / 100
    if not s:
        return None
    return 1, 1 - s * (.13 + .19 * w), 1 - s * (.4 + .3 * w)


# --- monitors --------------------------------------------------------------

def packet(data):
    msg = bytes([0x51, 0x80 | len(data), *data])
    return msg + bytes([reduce(xor, msg, 0x6E)])


def send(bus, code, value):
    with open('/dev/' + bus, 'r+b', buffering=0) as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # the service and the window take turns
        fcntl.ioctl(f, 0x703, 0x37)
        f.write(packet([3, code, value >> 8, value & 255]))
        time.sleep(.05)  # DDC/CI minimum gap


def query(bus, code):
    """(current value, maximum)"""
    for attempt in range(4):
        try:
            with open('/dev/' + bus, 'r+b', buffering=0) as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                fcntl.ioctl(f, 0x703, 0x37)
                f.write(packet([1, code]))
                time.sleep(.07)
                r = f.read(11)
            if len(r) != 11 or r[2] != 2 or r[4] != code or reduce(xor, r, 0x50):
                raise OSError('bad reply')
            if r[3]:
                raise OSError('control not supported')
            return int.from_bytes(r[8:10], 'big'), int.from_bytes(r[6:8], 'big')
        except OSError:
            if attempt == 3:
                raise
            time.sleep(.1)


def read(bus, code):
    return query(bus, code)[0]


def set_light(bus, top, percent, confirm=False):
    v = round(top * percent / 100)
    if not confirm or read(bus, LIGHT) != v:
        send(bus, LIGHT, v)


def nudge(cfg, percent):
    """Moves the brightness of every monitor in use up or down."""
    found = monitor_ids()
    for m in cfg['monitors']:
        try:
            bus = found[m['id']][0]
            now, top = query(bus, LIGHT)
            send(bus, LIGHT, max(0, min(top, now + round(top * percent / 100))))
        except (OSError, KeyError):
            pass  # off, unplugged or without brightness control


def graphics_buses():
    """Only buses that belong to a graphics card (PCI class 03), never the mainboard's."""
    for p in sorted(Path('/sys/class/i2c-dev').glob('i2c-*'), key=lambda p: int(p.name[4:])):
        for parent in p.resolve().parents:
            c = parent / 'class'
            if c.is_file():
                if c.read_text().startswith('0x03'):
                    yield p.name
                break


def bus_edids():
    found = {}
    for bus in graphics_buses():
        try:
            with open('/dev/' + bus, 'r+b', buffering=0) as f:
                fcntl.ioctl(f, 0x703, 0x50)
                f.write(b'\0')
                data = f.read(128)
            if data[:8] == b'\0\xff\xff\xff\xff\xff\xff\0':
                found[bus] = data
        except OSError:
            pass
    return found


def monitor_ids():
    """{id: (bus, edid)}. The id follows the monitor, not the port."""
    found = {}
    for bus, data in bus_edids().items():
        key = base = hashlib.sha1(data).hexdigest()[:12]
        n = 2
        while key in found:  # identical monitors without serial numbers
            key, n = f'{base}-{n}', n + 1
        found[key] = (bus, data)
    return found


def monitor_name(data):
    return next((data[i + 5:i + 18].decode('ascii', 'replace').strip()
                 for i in (54, 72, 90, 108) if data[i:i + 4] == b'\0\0\0\xfc'), 'Monitor')


def detect():
    out = []
    for key, (bus, data) in monitor_ids().items():
        try:
            values = [read(bus, c) for c in GAINS]
        except OSError:
            values = None
        try:
            light = query(bus, LIGHT)
        except OSError:
            light = None
        out.append(dict(id=key, name=monitor_name(data), bus=bus, gains=values, light=light))
    return out


class Monitors:
    """Applies multipliers. Original values stay on disk until they are restored."""

    def __init__(self, file=ORIGINALS):
        self.file, self.base = file, load(file)
        self.bus, self.done, self.sent = {}, {}, {}
        self.retry, self.wait = {}, {}
        # Brightness before dimming, and what was sent since: {id: {day, sent}}, or {id: {left}}
        # when you changed it yourself and it is left alone until the night is over.
        self.light_file = file.with_name('brightness.json')
        self.lights, self.dimmed = load(self.light_file), {}

    def find(self, key):
        if key not in self.bus:
            self.bus[key] = monitor_ids()[key][0]
        return self.bus[key]

    def failed(self, what, e):
        if what not in self.wait:
            reason = 'not reachable' if isinstance(e, KeyError) else e or 'not reachable'
            print(f'{what}: {reason}; will keep trying', file=sys.stderr, flush=True)
        self.wait[what] = min(60, 2 * self.wait.get(what, 7.5))
        self.retry[what] = time.monotonic() + self.wait[what]

    def worked(self, what):
        self.retry.pop(what, None)
        if self.wait.pop(what, None):
            print(f'{what}: working again', file=sys.stderr, flush=True)

    def write(self, key, want, confirm):
        sent = self.sent.setdefault(key, {})
        for code, original, k in zip(GAINS, self.base[key], want or (1, 1, 1)):
            v = round(original * k)
            if confirm:
                for _ in range(3):
                    if read(self.bus[key], code) == v:
                        break
                    send(self.bus[key], code, v)
                else:
                    if read(self.bus[key], code) != v:
                        raise OSError('value not accepted')
            elif sent.get(code) != v:
                send(self.bus[key], code, v)
            sent[code] = v

    def apply(self, key, want, confirm=True, force=False):
        if want is None and key not in self.base:
            return True
        if key in self.done and self.done[key] == want:
            return True
        if not force and time.monotonic() < self.retry.get(key, 0):
            return False
        try:
            self.find(key)
            if key not in self.base:
                self.base[key] = [read(self.bus[key], c) for c in GAINS]
                save(self.file, self.base)
            self.done.pop(key, None)
            self.write(key, want, confirm)
        except (OSError, KeyError) as e:
            for d in (self.bus, self.sent, self.done):
                d.pop(key, None)
            self.failed(key, e)
            return False
        self.worked(key)
        if confirm:
            self.done[key] = want
            if want is None:
                del self.base[key], self.done[key]
                save(self.file, self.base)
        return True

    def note(self, key, state):
        self.lights.pop(key, None)
        if state:
            self.lights[key] = state
        save(self.light_file, self.lights)

    def dim(self, key, level, night, force=False):
        """Lowers the brightness by level (0 to 1) as the night comes in, and brings it back."""
        cut, state, what = level * night, self.lights.get(key), key + ' brightness'
        if self.dimmed.get(key, 0 if not state else None) == cut:
            return True
        if state and 'left' in state and (not cut or state['left'] != level):
            self.note(key, None)
            state = None
        if state and 'left' in state or not (state or cut):
            self.dimmed[key] = cut
            return True
        if not force and time.monotonic() < self.retry.get(what, 0):
            return False
        try:
            bus = self.find(key)
            got = start = query(bus, LIGHT)[0]
            if state and start not in state['sent']:  # you changed it
                self.note(key, dict(left=level) if cut else None)
            else:
                day = state['day'] if state else start
                goal = round(day * (1 - cut))
                for _ in range(3):
                    if got == goal:
                        break
                    self.note(key, dict(day=day, sent=[got, goal]))  # first, in case of a crash
                    send(bus, LIGHT, goal)
                    got = query(bus, LIGHT)[0]
                if not cut and got == start != goal:
                    raise OSError('value not accepted')
                self.note(key, dict(day=day, sent=[got]) if cut else None)
        except (OSError, KeyError) as e:
            self.bus.pop(key, None)
            self.failed(what, e)
            return False
        self.dimmed[key] = cut
        self.worked(what)
        return True

    def restore(self):
        return all([self.apply(key, None, force=True) for key in list(self.base)]
                   + [self.dim(key, 0, 0, force=True) for key, s in list(self.lights.items()) if 'day' in s])


# --- top bar icon ----------------------------------------------------------

TRAY_XML = '''<node><interface name="org.kde.StatusNotifierItem">
<property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
<property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
<property name="IconName" type="s" access="read"/><property name="ItemIsMenu" type="b" access="read"/>
<property name="Menu" type="o" access="read"/>
<method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
<method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method></interface>
<interface name="com.canonical.dbusmenu">
<property name="Version" type="u" access="read"/><property name="Status" type="s" access="read"/>
<property name="TextDirection" type="s" access="read"/><property name="IconThemePath" type="as" access="read"/>
<method name="GetLayout"><arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
<arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/></method>
<method name="GetGroupProperties"><arg type="ai" direction="in"/><arg type="as" direction="in"/>
<arg type="a(ia{sv})" direction="out"/></method>
<method name="GetProperty"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
<method name="Event"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/>
<arg type="u" direction="in"/></method>
<method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
<method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
<method name="AboutToShowGroup"><arg type="ai" direction="in"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/></method>
<signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal></interface></node>'''


def open_window():
    # Its own unit, so the window outlives a restart of the night light.
    keep = [f'--setenv={k}' for k in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME') if k in os.environ]
    subprocess.Popen(['systemd-run', '--user', '--collect', '--quiet', *keep,
                      sys.executable, os.path.realpath(__file__), 'window'])


def tray():
    """Shows the icon while the 'icon' setting is on. Runs in a thread of the service."""
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        return
    V = GLib.Variant
    entries = {1: 'Open Dusk', 2: '', 3: 'Auto', 4: 'On', 5: 'Off', 6: '', 7: 'Hide this icon'}
    modes = {3: 'auto', 4: 'on', 5: 'off'}
    state = dict(conn=None, rev=1, mode=None)

    def props(i):
        if i == 0:
            return {'children-display': V('s', 'submenu')}
        if not entries.get(i):
            return {'type': V('s', 'separator')}
        out = {'label': V('s', entries[i])}
        if i in modes:
            out['toggle-type'] = V('s', 'radio')
            out['toggle-state'] = V('i', (DEFAULTS | load(CONFIG))['mode'] == modes[i])
        return out

    def clicked(i, event):
        if event != 'clicked':
            return
        if i == 1:
            open_window()
        elif i in modes:
            save(CONFIG, DEFAULTS | load(CONFIG) | dict(mode=modes[i]))
        elif i == 7:
            save(CONFIG, DEFAULTS | load(CONFIG) | dict(icon=False))

    steps = queue.SimpleQueue()

    def scroll():
        while True:
            total = steps.get()
            while not steps.empty():
                total += steps.get()
            nudge(DEFAULTS | load(CONFIG), 5 * total)
    threading.Thread(target=scroll, daemon=True).start()
    # GNOME passes the wheel on with the opposite sign.
    up = -1 if 'GNOME' in os.environ.get('XDG_CURRENT_DESKTOP', '') else 1

    def call(conn, sender, path, iface, method, args, invocation):
        a, out = args.unpack(), None
        if method in ('Activate', 'SecondaryActivate'):
            open_window()
        elif method == 'Scroll' and a[0] and a[1].lower() == 'vertical':
            steps.put(up if a[0] > 0 else -up)
        elif method == 'GetLayout':
            kids = [V('(ia{sv}av)', (i, props(i), [])) for i in entries] if a[0] == 0 else []
            out = V('(u(ia{sv}av))', (state['rev'], (a[0], props(a[0]), kids)))
        elif method == 'GetGroupProperties':
            out = V('(a(ia{sv}))', ([(i, props(i)) for i in a[0] or [0, *entries]],))
        elif method == 'GetProperty':
            out = V('(v)', (props(a[0]).get(a[1], V('s', '')),))
        elif method == 'Event':
            clicked(a[0], a[1])
        elif method == 'EventGroup':
            for e in a[0]:
                clicked(e[0], e[1])
            out = V('(ai)', ([],))
        elif method == 'AboutToShow':
            out = V('(b)', (False,))
        elif method == 'AboutToShowGroup':
            out = V('(aiai)', ([], []))
        invocation.return_value(out)

    def prop(conn, sender, path, iface, name):
        if iface == 'com.canonical.dbusmenu':
            return dict(Version=V('u', 3), Status=V('s', 'normal'), TextDirection=V('s', 'ltr'),
                        IconThemePath=V('as', []))[name]
        return dict(Category=V('s', 'Hardware'), Id=V('s', APP), Title=V('s', 'Monitor Dusk'),
                    Status=V('s', 'Active'), IconName=V('s', APP + '-symbolic'), ItemIsMenu=V('b', False),
                    Menu=V('o', '/MenuBar'))[name]

    def show():
        # A connection of its own: closing it is what removes the icon.
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION)
        flags = Gio.DBusConnectionFlags
        conn = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION)
        conn.set_exit_on_close(False)
        for path, info in zip(('/StatusNotifierItem', '/MenuBar'), Gio.DBusNodeInfo.new_for_xml(TRAY_XML).interfaces):
            conn.register_object(path, info, call, prop, None)
        name = f'org.kde.StatusNotifierItem-{os.getpid()}-1'
        Gio.bus_own_name_on_connection(conn, name, Gio.BusNameOwnerFlags.NONE, None, None)
        watcher = 'org.kde.StatusNotifierWatcher'
        # Also runs again whenever the desktop's panel restarts.
        Gio.bus_watch_name_on_connection(conn, watcher, Gio.BusNameWatcherFlags.NONE, lambda c, *_: c.call(
            watcher, '/StatusNotifierWatcher', watcher, 'RegisterStatusNotifierItem', V('(s)', (name,)),
            None, Gio.DBusCallFlags.NONE, -1, None), None)
        return conn

    def check():
        cfg = DEFAULTS | load(CONFIG)
        try:
            if state['conn'] and state['conn'].is_closed():
                state['conn'] = None
            if cfg['icon'] and not state['conn']:
                state['conn'] = show()
            elif not cfg['icon'] and state['conn']:
                state['conn'].close_sync(None)
                state['conn'] = None
            if state['conn'] and cfg['mode'] != state['mode']:
                state['mode'], state['rev'] = cfg['mode'], state['rev'] + 1
                state['conn'].emit_signal(None, '/MenuBar', 'com.canonical.dbusmenu', 'LayoutUpdated',
                                          V('(ui)', (state['rev'], 0)))
        except GLib.Error as e:
            print('top bar icon:', e.message, file=sys.stderr, flush=True)
        return True
    check()
    GLib.timeout_add(1000, check)
    GLib.MainLoop().run()


# --- commands --------------------------------------------------------------

def run():
    guard = lock()
    if not guard:
        sys.exit('monitor-dusk is already running.')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    threading.Thread(target=tray, daemon=True).start()
    mons, wanted, since = Monitors(), None, 0
    try:
        while True:
            tmp = load(PREVIEW)
            live = tmp.get('until', 0) > time.time()
            cfg = DEFAULTS | (tmp if live else load(CONFIG))
            now = datetime.now(timezone.utc)
            f, night = factors(cfg, now), strength(cfg, now)
            used = {m['id'] for m in cfg['monitors']}
            want = {key: None for key in mons.base} | {
                m['id']: f for m in cfg['monitors'] if m.get('colour', True)}
            changed = want != wanted
            if changed:
                wanted, since = want, time.monotonic()
            settled = time.monotonic() - since >= 1
            if changed or settled:  # follow a moving slider, then confirm
                for key, k in want.items():
                    mons.apply(key, k, confirm=settled)
            for key in used | set(mons.lights):
                mons.dim(key, cfg['dim'] / 100 if key in used else 0, night)
            time.sleep(.05 if live else .5)
    except KeyboardInterrupt:
        pass
    finally:
        mons.restore()


def ask(text, default=''):
    return input(f'{text}{f" [{default}]" if default else ""}: ').strip() or default


def choose_city():
    table = cities()
    here = table.get(system_zone(), ('',))[0]
    print('\nWhere are you? Used only on this computer, for sunrise and sunset.')
    while True:
        text = ask('City, or latitude,longitude', here)
        m = re.fullmatch(r'\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*', text)
        if m and abs(float(m[1])) <= 90 and abs(float(m[2])) <= 180:
            return dict(city='Custom', lat=float(m[1]), lon=float(m[2]))
        hits = [(tz, c) for tz, c in table.items() if text and text.lower() in c[0].lower()]
        hits = [h for h in hits if h[1][0].lower() == text.lower()] or hits
        if len(hits) > 1:
            for i, (tz, _) in enumerate(hits[:15], 1):
                print(f'  {i}. {tz}')
            n = ask('Number', '1')
            hits = [hits[int(n) - 1]] if n.isdigit() and 0 < int(n) <= min(15, len(hits)) else []
        if hits:
            name, lat, lon = hits[0][1]
            return dict(city=name, lat=lat, lon=lon)
        print('Not in the list. Try the nearest big city, or coordinates such as 39.93,32.86')


def setup():
    guard = lock()
    if not guard:
        sys.exit(f'Stop it first: systemctl --user stop {APP}')
    mons = Monitors()
    if not mons.restore():
        sys.exit('Could not restore a monitor from last time. Turn it on and run setup again.')
    cfg = DEFAULTS | load(CONFIG) | choose_city()
    print('\nTurn off any other night light first. Looking for monitors...')
    if not any(os.access('/dev/' + b, os.R_OK | os.W_OK) for b in graphics_buses()):
        sys.exit('No access to the monitor control lines. Run the installer again, or log out and in.')
    cfg['monitors'] = []
    for m in detect():
        if not m['gains'] and m['light']:
            if ask(f'\n{m["name"]}: no colour control, only brightness. Use it? y/n', 'y').lower()[0] == 'y':
                cfg['monitors'].append(dict(id=m['id'], name=m['name'], colour=False))
            continue
        if not m['gains']:
            print(f'\n{m["name"]}: no colour control. Look for "DDC/CI" in its own menu and turn it on.')
            continue
        if ask(f'\n{m["name"]}: use the night light on it? y/n', 'y').lower()[0] != 'y':
            continue
        try:
            ok = mons.apply(m['id'], (1, .7, .4))
            seen = ok and ask('It should look orange now. Does it? y/n', 'y').lower()[0] == 'y'
        finally:
            mons.restore()
        if seen:
            cfg['monitors'].append(dict(id=m['id'], name=m['name']))
        else:
            print('Skipped. Many monitors need their colour preset set to "Custom" or "User" first.')
    save(CONFIG, cfg)
    names = ', '.join(m['name'] for m in cfg['monitors']) or 'no monitors'
    print(f'\nSaved: {cfg["city"]}, {names}. {next_change(cfg)}.')
    if not cfg['monitors']:
        sys.exit(1)


CSS = '''
window, headerbar { background: #0b0c0f; color: #e9e7e3; border: none; box-shadow: none; }
headerbar { min-height: 40px; padding: 0 10px 0 24px; }
window * { font-family: Inter, "Open Sans", Cantarell, sans-serif; text-shadow: none; -gtk-icon-shadow: none; }
.brand { font-size: 11px; letter-spacing: 3px; color: #8d8b87; }
.time { font-size: 54px; font-weight: 200; }
.dim { font-size: 13px; color: #8d8b87; }
.value { font-size: 13px; font-feature-settings: "tnum"; }
entry { background: none; border: none; box-shadow: none; padding: 0; min-height: 24px; font-size: 13px;
  color: #e9e7e3; caret-color: #e9e7e3; border-bottom: 1px solid #2a2c31; border-radius: 0; }
entry:focus { border-bottom-color: #8d8b87; }
button { background: none; border: none; box-shadow: none; outline: none; color: #8d8b87; }
button:hover { color: #e9e7e3; }
.mode { border-radius: 9px; padding: 8px 0; font-size: 13px; }
.mode:checked { background: #1d1f24; color: #ffffff; }
.mode:focus, scale:focus, switch:focus { outline: 1px solid #55575d; }
.modes { background: #131418; border-radius: 11px; padding: 2px; }
scale { padding: 6px 0; }
scale trough { min-height: 2px; background: #24262b; border: none; border-radius: 1px; }
scale highlight { min-height: 2px; border: none; border-radius: 1px; background: ACCENT; }
scale slider { min-width: 14px; min-height: 14px; margin: -7px; border: none; border-radius: 7px;
  background: #f4f2ee; box-shadow: none; }
switch:disabled, scale:disabled { opacity: .4; }
.line { background: #1d1f24; min-height: 1px; }
switch { background: #24262b; border: none; border-radius: 10px; min-height: 18px; font-size: 1px; color: transparent; }
switch image { color: transparent; }
switch:checked { background: ACCENT; }
switch slider { min-width: 18px; min-height: 18px; border: none; border-radius: 9px; background: #f4f2ee; box-shadow: none; }
'''


def window():
    guard = lock(APP + '-window')
    if not guard:  # already open: ask that one to come to the front
        try:
            os.kill(int((RUNTIME / (APP + '-window.lock')).read_text()), signal.SIGUSR1)
        except (OSError, ValueError):
            pass  # still starting
        return
    guard.truncate(0)
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
    cfg = DEFAULTS | load(CONFIG)
    touched = 0
    style = Gtk.CssProvider()
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), style, 900)

    def text(value, css, **props):
        label = Gtk.Label(label=value, xalign=0, **props)
        label.get_style_context().add_class(css)
        return label

    def tint():
        """The colour white turns into at the current settings."""
        return factors(cfg | dict(mode='on'), datetime.now(timezone.utc)) or (1, 1, 1)

    win = Gtk.Window(title='Monitor Dusk', default_width=400, resizable=False,
                     window_position=Gtk.WindowPosition.CENTER)
    bar = Gtk.HeaderBar(show_close_button=False)
    bar.set_custom_title(Gtk.Box())
    bar.pack_start(text('DUSK', 'brand'))
    shut = Gtk.Button.new_from_icon_name('window-close-symbolic', Gtk.IconSize.MENU)
    shut.get_accessible().set_name('Close')
    shut.connect('clicked', lambda *_: win.destroy())
    bar.pack_end(shut)
    win.set_titlebar(bar)
    win.set_title('Monitor Dusk')
    page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    win.add(page)

    sky = Gtk.Image()
    page.add(sky)

    def draw():
        """Today's sun: the line is the horizon, the dot is now."""
        w, h = 400, 164
        now = datetime.now().astimezone()
        start = now.replace(hour=0, minute=0, second=0)
        heights = [elevation(start + timedelta(minutes=m), cfg['lat'], cfg['lon']) for m in range(0, 1441, 10)]
        top, low = max(max(heights), 8), min(min(heights), -8)

        def y(e):
            return 24 + (top - e) / (top - low) * (h - 60)  # the glow fits under the lowest point
        color = 'rgb(%d,%d,%d)' % tuple(round(255 * c) for c in tint())
        line = ' '.join(f'{i * w / 144:.1f},{y(e):.1f}' for i, e in enumerate(heights))
        zero = round(y(0))
        x, dot = (now.hour * 60 + now.minute) / 1440 * w, y(elevation(now, cfg['lat'], cfg['lon']))
        svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}"><defs>
<clipPath id="day"><rect width="{w}" height="{zero}"/></clipPath>
<clipPath id="night"><rect y="{zero}" width="{w}" height="{h}"/></clipPath>
<linearGradient id="fade"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".15" stop-color="#fff"
 stop-opacity=".22"/><stop offset=".85" stop-color="#fff" stop-opacity=".22"/><stop offset="1" stop-color="#fff"
 stop-opacity="0"/></linearGradient><radialGradient id="glow"><stop offset="0" stop-color="{color}"
 stop-opacity=".38"/><stop offset="1" stop-color="{color}" stop-opacity="0"/></radialGradient></defs>
<g fill="none" stroke="{color}" stroke-width="1.5"><polyline points="{line}" clip-path="url(#day)" opacity=".85"/>
<polyline points="{line}" clip-path="url(#night)" opacity=".28"/></g>
<rect y="{zero}" width="{w}" height="1" fill="url(#fade)"/>
<circle cx="{x:.1f}" cy="{dot:.1f}" r="36" fill="url(#glow)"/>
<circle cx="{x:.1f}" cy="{dot:.1f}" r="5.5" fill="{color}"/></svg>'''
        loader = GdkPixbuf.PixbufLoader()
        loader.write(svg.encode())
        loader.close()
        sky.set_from_pixbuf(loader.get_pixbuf())
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22, margin=24, margin_top=4)
    page.add(box)
    head = Gtk.Box(spacing=16)
    clock, event = text('', 'time'), text('', 'dim', valign=Gtk.Align.CENTER)
    head.add(clock)
    place = Gtk.Box(spacing=8, valign=Gtk.Align.END, margin_bottom=10)
    place.add(event)
    head.add(place)
    box.add(head)

    def refresh(*_):
        name, _, at = next_change(cfg).rpartition(' ')
        clock.set_text(at if ':' in at else '\u2014')
        event.set_text(name + ' in' if ':' in at else next_change(cfg) + ' in')
        color = 'rgb(%d,%d,%d)' % tuple(round(255 * c) for c in tint())
        style.load_from_data(CSS.replace('ACCENT', color).encode())
        draw()
        # Moving a slider shows the night colours for a moment, even in daytime.
        show = dict(mode='on') if time.time() - touched < 2.5 else {}
        save(PREVIEW, cfg | dict(until=time.time() + 4) | show)
        return True

    def change(**values):
        cfg.update(values)
        save(CONFIG, cfg)
        refresh()

    names = {f'{c[0]} ({tz.split("/")[0]})': c for tz, c in cities().items()}
    store = Gtk.ListStore(str)
    for n in sorted(names):
        store.append([n])
    city = Gtk.Entry(text=cfg['city'], placeholder_text='City', width_chars=13, has_frame=False)
    done = Gtk.EntryCompletion(model=store, text_column=0, minimum_key_length=1)
    done.set_match_func(lambda c, key, it: key in store[it][0].lower())
    city.set_completion(done)

    def picked(entry):
        if entry.get_text() in names:
            name, lat, lon = names[entry.get_text()]
            change(city=name, lat=lat, lon=lon)
            GLib.idle_add(lambda: (entry.set_text(name), page.grab_focus(), False)[2])
    city.connect('changed', picked)
    place.add(city)

    modes = Gtk.Box(homogeneous=True)
    modes.get_style_context().add_class('modes')
    first = None
    for key, name in (('auto', 'Auto'), ('on', 'On'), ('off', 'Off')):
        b = Gtk.RadioButton.new_with_label_from_widget(first, name)
        first = first or b
        b.set_mode(False)
        b.get_style_context().add_class('mode')
        b.set_active(cfg['mode'] == key)
        b.connect('toggled', lambda w, k=key: w.get_active() and change(mode=k))
        modes.pack_start(b, True, True, 0)
    box.add(modes)

    def slider(parent, name, start, moved):
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        row = Gtk.Box()
        value = text(str(start), 'value')
        row.pack_start(text(name, 'dim'), True, True, 0)
        row.add(value)
        s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        s.set_draw_value(False)
        s.set_value(start)
        s.get_accessible().set_name(name)

        def update(w):
            value.set_text(str(round(w.get_value())))
            moved(round(w.get_value()))
        s.connect('value-changed', update)
        group.add(row)
        group.add(s)
        parent.add(group)
        return s, value

    # Brightness belongs to the monitor: it is not saved here, and the service never touches it.
    lights, job, wake, dragged, seen = [], [], threading.Event(), 0, None

    def targets():
        on = {x['id'] for x in cfg['monitors']}
        return [m for m in lights if m['id'] in on and m['light'][1]]

    def dim(percent):
        nonlocal dragged
        if light.get_sensitive():
            dragged = time.time()
            ms = targets()
            for m in ms:
                m['light'] = round(m['light'][1] * percent / 100), m['light'][1]
            job[:] = [(ms, percent)]
            wake.set()

    def follow():
        """Sends the latest slider position, then checks it once the slider rests."""
        last = None
        while True:
            confirm = not wake.wait(.5 if last else None)
            if not confirm:
                wake.clear()
                last = job[0]
            ms, percent = last
            for m in ms:
                try:
                    set_light(m['bus'], m['light'][1], percent, confirm)
                except OSError as e:
                    print(f'{m["name"]}: brightness: {e}', file=sys.stderr, flush=True)
            if confirm:
                last = None

    def show_light():
        """The slider follows the first monitor that is switched on."""
        ms = targets()
        light.set_sensitive(False)  # showing a value must not send it
        if ms:
            now, top = ms[0]['light']
            light.set_value(100 * now / top)
            light_value.set_text(str(round(100 * now / top)))
            light.set_sensitive(True)
        else:
            light_value.set_text('\u2014')

    def reread():
        """Keeps the slider true while the night light dims the monitor."""
        nonlocal seen
        try:
            stamp = ORIGINALS.with_name('brightness.json').stat().st_mtime_ns
        except OSError:
            stamp = None
        if stamp != seen and time.time() - dragged > 2:
            seen = stamp

            def work(ms):
                for m in ms:
                    try:
                        m['light'] = query(m['bus'], LIGHT)
                    except OSError:
                        pass
                GLib.idle_add(lambda: time.time() - dragged > 2 and show_light() and None)
            threading.Thread(target=work, args=(list(lights),), daemon=True).start()
        return True
    GLib.timeout_add(1000, reread)

    light, light_value = slider(box, 'Brightness', 0, dim)
    show_light()
    threading.Thread(target=follow, daemon=True).start()

    def night(key):
        def moved(v):
            nonlocal touched
            touched = time.time()
            change(**{key: v})
        return moved
    evening = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=4)
    evening.add(text('AT NIGHT', 'brand'))
    box.add(evening)
    for key, name in (('intensity', 'Intensity'), ('warmth', 'Warmth'), ('dim', 'Dimming')):
        slider(evening, name, cfg[key], night(key))

    line = Gtk.Box()
    line.get_style_context().add_class('line')
    box.add(line)
    rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.add(rows)
    screens = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    # Rows are there from the start, because the window can't grow once it is open.
    for _, data in monitor_ids().values():
        row = Gtk.Box(height_request=20)
        row.add(text(monitor_name(data), 'dim'))
        screens.add(row)
    if not screens.get_children():
        screens.add(text('No monitors found', 'dim'))
    rows.add(screens)

    def toggled(switch, _, m):
        rest = [x for x in cfg['monitors'] if x['id'] != m['id']]
        change(monitors=rest + ([dict(id=m['id'], name=m['name']) | ({} if m['gains'] else dict(colour=False))]
                              if switch.get_active() else []))
        show_light()

    def usable(m):
        return m['gains'] or m['light']

    def found(items):
        for child in screens.get_children():
            screens.remove(child)
        for m in items:
            row = Gtk.Box(height_request=20)
            row.pack_start(text(m['name'], 'value' if usable(m) else 'dim'), True, True, 0)
            if usable(m):
                if not m['gains']:
                    row.add(text('Brightness only', 'dim', margin_end=12))
                s = Gtk.Switch(active=any(x['id'] == m['id'] for x in cfg['monitors']), valign=Gtk.Align.CENTER)
                s.get_accessible().set_name(m['name'])
                s.connect('notify::active', toggled, m)
                row.add(s)
            else:
                row.add(text('No control', 'dim'))
            screens.add(row)
        if not items:
            screens.add(text('No monitors found', 'dim'))
        screens.show_all()
        lights[:] = [m for m in items if m['light']]
        show_light()
    threading.Thread(target=lambda: GLib.idle_add(found, detect()), daemon=True).start()

    def option(name, active, action, enabled=True):
        row = Gtk.Box(height_request=20)
        row.pack_start(text(name, 'value'), True, True, 0)
        s = Gtk.Switch(active=active, sensitive=enabled, valign=Gtk.Align.CENTER)
        s.get_accessible().set_name(name)
        s.connect('notify::active', lambda w, _: action(w.get_active()))
        row.add(s)
        rows.add(row)

    def service(*args):
        return subprocess.run(['systemctl', '--user', *args, APP], capture_output=True, text=True).stdout.strip()
    login = service('is-enabled')
    option('Top bar icon', cfg['icon'], lambda on: change(icon=on))
    option('Start at login', login == 'enabled', lambda on: service('enable' if on else 'disable'),
           login in ('enabled', 'disabled'))

    def close(*_):
        PREVIEW.unlink(missing_ok=True)
        Gtk.main_quit()
    win.connect('destroy', close)
    page.set_can_focus(True)
    refresh()
    win.show_all()
    page.grab_focus()

    def front():
        win.hide()  # Wayland ignores a plain request for focus
        win.show()
        return True
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, front)
    guard.write(str(os.getpid()))
    guard.flush()
    GLib.timeout_add(1000, refresh)
    Gtk.main()


def status():
    for m in detect():
        print(f'{m["name"]}  ({m["bus"]})  red/green/blue: {m["gains"] or "no colour control"}  '
              f'brightness: {m["light"][0] if m["light"] else "no control"}')


def restore():
    guard = lock()
    if not guard:
        sys.exit(f'Stop it first: systemctl --user stop {APP}')
    sys.exit(0 if Monitors().restore() else 1)


def uninstall():
    """Undoes install.sh. The monitors come first: nothing is removed until they are restored."""
    data = HOME / '.local/share'
    files = [CONFIG.parent.parent / f'systemd/user/{APP}.service', HOME / '.local/bin' / APP,
             data / f'applications/{APP}.desktop', data / f'icons/hicolor/scalable/apps/{APP}-symbolic.svg',
             data / APP / 'monitor_dusk.py', CONFIG, ORIGINALS, ORIGINALS.with_name('brightness.json'), PREVIEW,
             RUNTIME / (APP + '.lock'), RUNTIME / (APP + '-window.lock')]
    system = [f for f in SYSTEM_FILES if os.path.exists(f)]
    if ask("Restore the monitor's colours and remove Monitor Dusk? y/n", 'n').lower()[0] != 'y':
        sys.exit('Nothing was removed.')
    window_guard = lock(APP + '-window')
    if not window_guard:
        sys.exit('Close the Monitor Dusk window first, then run this again. Nothing was removed.')
    subprocess.run(['systemctl', '--user', 'stop', APP], stderr=subprocess.DEVNULL)
    guard = lock()
    if not guard:
        sys.exit('The night light is still running somewhere. Stop it, then run this again. Nothing was removed.')
    mons = Monitors()
    if not mons.restore():
        print('\nA monitor could not be reached, so its colours are not restored.\n'
              'The best fix is to turn it on and run this again. Its own red, green and blue values are:')
        for values in mons.base.values():
            print('  ' + ', '.join(map(str, values)))
        if ask('Remove anyway? y/n', 'n').lower()[0] != 'y':
            sys.exit('Nothing was removed. The night light is stopped.')
    if system:
        print('\nRemoving the monitor permission needs your password:')
        print(*('  ' + f for f in system), sep='\n')
        if subprocess.run(['sudo', 'rm', '-f', *system]).returncode:
            sys.exit('\nThe permission was not removed, so everything else was left too.\n'
                     'The night light is stopped. Run this again to finish.')
        subprocess.run(['sudo', 'udevadm', 'control', '--reload'])
        subprocess.run(['sudo', 'udevadm', 'trigger', '--subsystem-match=i2c-dev'])
    subprocess.run(['systemctl', '--user', 'disable', APP], stderr=subprocess.DEVNULL)
    for f in files:
        f.unlink(missing_ok=True)
    for folder in (data / APP, CONFIG.parent, ORIGINALS.parent):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    subprocess.run(['systemctl', '--user', 'daemon-reload'])
    print('\nRemoved.' + (' The permission ends fully when you next restart.' if system else ''))


if __name__ == '__main__':
    commands = dict(run=run, setup=setup, status=status, restore=restore, window=window, uninstall=uninstall)
    name = sys.argv[1] if len(sys.argv) > 1 else 'window'
    if name not in commands:
        sys.exit('Usage: monitor-dusk [window|setup|status|run|restore|uninstall]')
    try:
        commands[name]()
    except (KeyboardInterrupt, EOFError):
        sys.exit('\nStopped.')
