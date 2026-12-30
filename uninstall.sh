#!/usr/bin/env bash
# Restores the monitors, then removes everything install.sh added.
set -euo pipefail
app="$HOME/.local/share/monitor-dusk"
systemctl --user disable --now monitor-dusk 2>/dev/null || true
if [ -f "$app/monitor_dusk.py" ] && ! python3 "$app/monitor_dusk.py" restore; then
  echo 'A monitor could not be restored. Turn it on and run this again.'
  exit 1
fi
rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/monitor-dusk.service" \
  "$HOME/.local/bin/monitor-dusk" "$HOME/.local/share/applications/monitor-dusk.desktop" \
  "$HOME/.local/share/icons/hicolor/scalable/apps/monitor-dusk-symbolic.svg" \
  "$app/monitor_dusk.py" "${XDG_CONFIG_HOME:-$HOME/.config}/monitor-dusk/config.json" \
  "${XDG_STATE_HOME:-$HOME/.local/state}/monitor-dusk/originals.json"
systemctl --user daemon-reload
sudo rm -f /etc/udev/rules.d/60-monitor-dusk.rules /etc/modules-load.d/monitor-dusk.conf
sudo udevadm control --reload
sudo udevadm trigger --subsystem-match=i2c-dev
echo 'Removed.'
