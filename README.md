# monitor-dusk

A small night light for Linux that warms the screen using the monitor's own
red, green and blue controls (DDC/CI).

It was made for COSMIC, where the overlay we tried first added an orange haze
to dark windows. Changing the monitor itself keeps blacks black. It doesn't
depend on the desktop, so it should work on others too.

## You need

- An external monitor with DDC/CI and adjustable colour. Laptop screens and many TVs won't work.
- Linux with systemd, and Python 3.9 or newer
- GTK 3 for Python, for the settings window (Debian/Ubuntu: `python3-gi gir1.2-gtk-3.0`)

## Install

Turn off any other night light first, then:

```bash
./install.sh
```

It asks for your city, finds your monitors, tests each one with you, and asks
whether to start at login.

It also asks for your password once, to let your user reach the graphics card's
monitor control lines. Any program you run can then use them too. The script
shows what it changes before it does it.

## Use

Click the moon in the top bar, or open **Monitor Dusk** from the app menu.
Changes are saved as you make them, and moving a slider shows the night colours
for a moment even in daytime.

You can hide the moon with **Top bar icon** in the window. The night light keeps
running. On GNOME, the moon only appears with an AppIndicator extension.

In a terminal:

| Command | What it does |
|---|---|
| `monitor-dusk status` | Shows your monitors and their current colour values |
| `monitor-dusk setup` | Runs the questions again (first: `systemctl --user stop monitor-dusk`) |
| `./uninstall.sh` | Restores your colours and removes everything |

Cities come from your system's timezone list. If yours is missing, pick the
nearest one or enter coordinates during setup. Nothing is sent anywhere.

## If it doesn't work

- **"No colour control":** turn on DDC/CI in the monitor's own menu.
- **Nothing changes:** set the monitor's colour preset to Custom or User.
- **Colours stuck after a crash:** they are saved on disk and restored when the
  service next stops or the sun is up. You can also run
  `systemctl --user stop monitor-dusk && monitor-dusk restore`.

## Status

The method was worked out on one desk: a Dell G2724D on an NVIDIA card. This
packaged version is new, and AMD and Intel are untested. Shared as is, without
support.
