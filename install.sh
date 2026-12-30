#!/usr/bin/env bash
# Installs monitor-dusk for the current user. Run as yourself, not with sudo.
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" -ne 0 ] || { echo 'Run this as your normal user, not root.'; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo 'Python 3.9 or newer is needed.'; exit 1; }
python3 -c "import gi; gi.require_version('Gtk', '3.0'); from gi.repository import Gtk" 2>/dev/null ||
  echo 'Note: the settings window needs GTK 3 for Python (Debian/Ubuntu: python3-gi gir1.2-gtk-3.0).'

cat <<'T'
Your monitor's colour controls are normally open to administrators only.
This step needs your password once. It will:
  - load the i2c-dev kernel module at startup
  - let the logged-in user, and any program they run, use the graphics card's
    monitor control lines (brightness, colour and similar)
./uninstall.sh removes both.
T
read -rp 'Allow this? y/n: ' ok
[[ "$ok" == [yY]* ]] || { echo 'Nothing was installed.'; exit 1; }
echo i2c-dev | sudo tee /etc/modules-load.d/monitor-dusk.conf >/dev/null
echo 'SUBSYSTEM=="i2c-dev", KERNEL=="i2c-[0-9]*", ATTRS{class}=="0x03*", TAG+="uaccess"' |
  sudo tee /etc/udev/rules.d/60-monitor-dusk.rules >/dev/null
sudo modprobe i2c-dev
sudo udevadm control --reload
sudo udevadm trigger --subsystem-match=i2c-dev
sudo udevadm settle

app="$HOME/.local/share/monitor-dusk"
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$app" "$units" "$HOME/.local/bin" "$HOME/.local/share/applications"
systemctl --user stop monitor-dusk 2>/dev/null || true
install -m 755 monitor_dusk.py "$app/monitor_dusk.py"
install -Dm 644 monitor-dusk-symbolic.svg \
  "$HOME/.local/share/icons/hicolor/scalable/apps/monitor-dusk-symbolic.svg"
ln -sf "$app/monitor_dusk.py" "$HOME/.local/bin/monitor-dusk"
cat > "$units/monitor-dusk.service" <<T
[Unit]
Description=Monitor Dusk night light

[Service]
ExecStart=/usr/bin/env python3 "$app/monitor_dusk.py" run
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
T
cat > "$HOME/.local/share/applications/monitor-dusk.desktop" <<T
[Desktop Entry]
Type=Application
Name=Monitor Dusk
Comment=Night light using the monitor's own colour controls
Icon=monitor-dusk-symbolic
Exec=python3 "$app/monitor_dusk.py" window
Categories=Settings;
T
python3 "$app/monitor_dusk.py" setup
systemctl --user daemon-reload
read -rp 'Start it automatically when you log in? y/n [y]: ' login
if [[ "${login:-y}" == [yY]* ]]; then
  systemctl --user enable monitor-dusk
else
  systemctl --user disable monitor-dusk 2>/dev/null || true
fi
systemctl --user start monitor-dusk
echo 'Done. Open "Monitor Dusk" from your app menu to adjust it.'
