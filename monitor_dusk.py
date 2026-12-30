#!/usr/bin/env python3
"""monitor-dusk: a night light that uses the monitor's own colour controls (DDC/CI)."""
import fcntl, hashlib, json, os, re, signal, sys, time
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
DEFAULTS = dict(city='', lat=0.0, lon=0.0, mode='auto', intensity=40, warmth=50, monitors=[])
GAINS = (0x16, 0x18, 0x1A)  # VCP codes: red, green, blue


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


def lock():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    f = open(RUNTIME / (APP + '.lock'), 'a')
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


def factors(cfg, when):
    """Red/green/blue multipliers, or None for the monitor's normal colours."""
    if cfg['mode'] == 'off' or not cfg['intensity'] or (cfg['mode'] == 'auto' and not is_night(when, cfg)):
        return None
    s, w = cfg['intensity'] / 100, cfg['warmth'] / 100
    return 1, 1 - s * (.13 + .19 * w), 1 - s * (.4 + .3 * w)


# --- monitors --------------------------------------------------------------

def packet(data):
    msg = bytes([0x51, 0x80 | len(data), *data])
    return msg + bytes([reduce(xor, msg, 0x6E)])


def send(bus, code, value):
    with open('/dev/' + bus, 'r+b', buffering=0) as f:
        fcntl.ioctl(f, 0x703, 0x37)
        f.write(packet([3, code, value >> 8, value & 255]))
        time.sleep(.05)  # DDC/CI minimum gap


def read(bus, code):
    for attempt in range(4):
        try:
            with open('/dev/' + bus, 'r+b', buffering=0) as f:
                fcntl.ioctl(f, 0x703, 0x37)
                f.write(packet([1, code]))
                time.sleep(.07)
                r = f.read(11)
            if len(r) != 11 or r[2] != 2 or r[4] != code or reduce(xor, r, 0x50):
                raise OSError('bad reply')
            if r[3]:
                raise OSError('control not supported')
            return int.from_bytes(r[8:10], 'big')
        except OSError:
            if attempt == 3:
                raise
            time.sleep(.1)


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


def detect():
    out = []
    for key, (bus, data) in monitor_ids().items():
        name = next((data[i + 5:i + 18].decode('ascii', 'replace').strip()
                     for i in (54, 72, 90, 108) if data[i:i + 4] == b'\0\0\0\xfc'), 'Monitor')
        try:
            values = [read(bus, c) for c in GAINS]
        except OSError:
            values = None
        out.append(dict(id=key, name=name, bus=bus, gains=values))
    return out


class Monitors:
    """Applies multipliers. Original values stay on disk until they are restored."""

    def __init__(self, file=ORIGINALS):
        self.file, self.base = file, load(file)
        self.bus, self.done, self.sent, self.retry = {}, {}, {}, {}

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
            if key not in self.bus:
                self.bus[key] = monitor_ids()[key][0]
            if key not in self.base:
                self.base[key] = [read(self.bus[key], c) for c in GAINS]
                save(self.file, self.base)
            self.done.pop(key, None)
            self.write(key, want, confirm)
        except (OSError, KeyError) as e:
            print(f'{key}: {e or "not reachable"}; trying again in 15 s', file=sys.stderr, flush=True)
            for d in (self.bus, self.sent, self.done):
                d.pop(key, None)
            self.retry[key] = time.monotonic() + 15
            return False
        if confirm:
            self.done[key] = want
            if want is None:
                del self.base[key], self.done[key]
                save(self.file, self.base)
        return True

    def restore(self):
        return all([self.apply(key, None, force=True) for key in list(self.base)])


# --- commands --------------------------------------------------------------

def run():
    guard = lock()
    if not guard:
        sys.exit('monitor-dusk is already running.')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    mons, wanted, since = Monitors(), None, 0
    try:
        while True:
            tmp = load(PREVIEW)
            live = tmp.get('until', 0) > time.time()
            cfg = DEFAULTS | (tmp if live else load(CONFIG))
            f = factors(cfg, datetime.now(timezone.utc))
            want = {key: None for key in mons.base} | {m['id']: f for m in cfg['monitors']}
            changed = want != wanted
            if changed:
                wanted, since = want, time.monotonic()
            settled = time.monotonic() - since >= 1
            if changed or settled:  # follow a moving slider, then confirm
                for key, k in want.items():
                    mons.apply(key, k, confirm=settled)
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
        sys.exit('No access to the monitor control lines. Run install.sh, or log out and in again.')
    cfg['monitors'] = []
    for m in detect():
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


def window():
    import threading
    import gi
    gi.require_version('Gtk', '3.0')
    from gi.repository import GLib, Gtk
    cfg = DEFAULTS | load(CONFIG)
    win = Gtk.Window(title='Monitor Dusk', default_width=400, window_position=Gtk.WindowPosition.CENTER)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=22)
    win.add(box)
    info = Gtk.Label(xalign=0)
    preview = Gtk.CheckButton(label='Preview night colours now')

    def refresh(*_):
        info.set_text(next_change(cfg))
        save(PREVIEW, cfg | dict(until=time.time() + 4) | (dict(mode='on') if preview.get_active() else {}))
        return True

    def change(**values):
        cfg.update(values)
        refresh()

    table = cities()
    names = {(f'{c[0]} ({tz.split("/")[0]})'): c for tz, c in table.items()}
    store = Gtk.ListStore(str)
    for n in sorted(names):
        store.append([n])
    city = Gtk.Entry(text=cfg['city'], placeholder_text='City')
    done = Gtk.EntryCompletion(model=store, text_column=0, minimum_key_length=1)
    done.set_match_func(lambda c, key, it: key in store[it][0].lower())
    city.set_completion(done)

    def picked(entry):
        if entry.get_text() in names:
            name, lat, lon = names[entry.get_text()]
            change(city=name, lat=lat, lon=lon)
    city.connect('changed', picked)
    box.add(city)
    box.add(info)
    modes = Gtk.ComboBoxText()
    for key, text in (('auto', 'Sunset to sunrise'), ('on', 'Always on'), ('off', 'Off')):
        modes.append(key, text)
    modes.set_active_id(cfg['mode'])
    modes.connect('changed', lambda m: change(mode=m.get_active_id()))
    box.add(modes)
    for key, text in (('intensity', 'Intensity'), ('warmth', 'Warmth')):
        row = Gtk.Box(spacing=10)
        row.add(Gtk.Label(label=text, xalign=0, width_chars=9))
        s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        s.set_value(cfg[key])
        s.set_value_pos(Gtk.PositionType.RIGHT)
        s.connect('value-changed', lambda w, k=key: change(**{k: round(w.get_value())}))
        row.pack_start(s, True, True, 0)
        box.add(row)
    preview.connect('toggled', refresh)
    box.add(preview)
    screens = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    screens.add(Gtk.Label(label='Looking for monitors...', xalign=0))
    box.add(screens)

    def toggled(button, m):
        rest = [x for x in cfg['monitors'] if x['id'] != m['id']]
        change(monitors=rest + ([dict(id=m['id'], name=m['name'])] if button.get_active() else []))

    def found(items):
        for child in screens.get_children():
            screens.remove(child)
        for m in items:
            b = Gtk.CheckButton(label=m['name'] + ('' if m['gains'] else ': no colour control'))
            b.set_sensitive(bool(m['gains']))
            b.set_active(any(x['id'] == m['id'] for x in cfg['monitors']))
            b.connect('toggled', toggled, m)
            screens.add(b)
        screens.show_all()
    threading.Thread(target=lambda: GLib.idle_add(found, detect()), daemon=True).start()

    def close(*_):
        PREVIEW.unlink(missing_ok=True)
        Gtk.main_quit()

    def keep(*_):
        save(CONFIG, cfg)
        close()
    buttons = Gtk.ButtonBox(layout_style=Gtk.ButtonBoxStyle.END, spacing=8)
    for text, fn in (('Cancel', close), ('Save', keep)):
        b = Gtk.Button(label=text)
        b.connect('clicked', fn)
        buttons.add(b)
    box.add(buttons)
    win.connect('destroy', close)
    win.show_all()
    refresh()
    GLib.timeout_add(1500, refresh)
    Gtk.main()


def status():
    for m in detect():
        print(f'{m["name"]}  ({m["bus"]})  red/green/blue: {m["gains"] or "no colour control"}')


def restore():
    guard = lock()
    if not guard:
        sys.exit(f'Stop it first: systemctl --user stop {APP}')
    sys.exit(0 if Monitors().restore() else 1)


if __name__ == '__main__':
    commands = dict(run=run, setup=setup, status=status, restore=restore, window=window)
    name = sys.argv[1] if len(sys.argv) > 1 else 'window'
    if name not in commands:
        sys.exit('Usage: monitor-dusk [window|setup|status|run|restore]')
    commands[name]()
