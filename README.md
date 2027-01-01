# Monitor Dusk

A night light for Linux that keeps blacks black.

![The Monitor Dusk window: a curve of today's sun, the time of sunset in Lisbon, and sliders for intensity and warmth](docs/hero.webp)

At sunset it warms the screen by lowering green and blue in the monitor itself.
At sunrise it puts your colours back.

![Two drawings of the same dark screen. With a tint over the picture, the black background turns brown. With the colour lowered in the monitor, it stays black.](docs/why.png)

Some night lights lay a transparent tint over the picture, which leaves a haze
on dark windows. This one lays nothing over it. The drawing shows the same warm
white made both ways.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/Hekaphysio/monitor-dusk/main/install.sh | bash
```

It checks what it needs, asks for your city, and tests each monitor with you.
Without `curl`, use `wget -qO-` in place of `curl -fsSL`.

It asks for your password once, to let your user reach the monitor's controls.
Any program you run can then change them too. You see the details first, and can
say no.

To read the script before running it:

```bash
curl -fsSLO https://raw.githubusercontent.com/Hekaphysio/monitor-dusk/main/install.sh
less install.sh
bash install.sh
```

**Update:** run the installer again. Your settings stay as they are.

## You need

- An external monitor with DDC/CI and adjustable colour. Laptop screens and many
  TVs won't work.
- Linux with systemd, and Python 3.9 or newer.
- GTK 3 for Python. If it is missing, the installer names the packages for
  Debian, Ubuntu, Fedora, Arch and openSUSE.

## Use

Open **Monitor Dusk** from the app menu, or click the moon in the top bar.
Changes are saved as you make them. Moving a slider shows the night colours for
a moment, even in daytime.

![The window at a gentle setting, with a pale accent, and at the strongest setting, with an orange accent](docs/warmth.webp)

The accent in the window is the colour white takes on at night.

**Brightness** sets the monitor's own backlight, day and night. Dusk doesn't
change it at sunset or put it back when it stops.

You can hide the moon with **Top bar icon**; the night light keeps running. On
GNOME, the moon needs an AppIndicator extension.

Your city is used only on your computer, to work out sunrise and sunset. If it
isn't in the list, pick the nearest one.

| Command | What it does |
|---|---|
| `monitor-dusk` | Opens the window |
| `monitor-dusk status` | Shows your monitors and their current colour values |
| `monitor-dusk uninstall` | Restores your colours, then removes everything |

If the command isn't found, log out and in, or use `~/.local/bin/monitor-dusk`.

## If it doesn't work

- **"No colour control":** turn on DDC/CI in the monitor's own menu.
- **Nothing changes:** set the monitor's colour preset to Custom or User.
- **The screen turns too orange:** turn off any other night light.
- **Colours stuck after a crash:** the originals are saved on disk. Run
  `systemctl --user stop monitor-dusk && monitor-dusk restore`.

## Status

New, and tested on one desk: a Dell G2724D on an NVIDIA card, with Pop!_OS and
COSMIC. AMD, Intel, and other desktops and distributions are untested. Shared as
is, without support.

[MIT licence](LICENSE)
