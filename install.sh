#!/usr/bin/env bash
# Installs or updates monitor-dusk for the current user. Run as yourself, not with sudo.
#   curl -fsSL https://github.com/Hekaphysio/monitor-dusk/releases/latest/download/install.sh | bash
# Everything is inside functions, and the last line starts them, so a download
# that breaks off halfway does nothing.
set -euo pipefail

source_url=https://github.com/Hekaphysio/monitor-dusk/releases/latest/download
files=(monitor_dusk.py monitor-dusk-symbolic.svg)
modules=/etc/modules-load.d/monitor-dusk.conf
rules=/etc/udev/rules.d/60-monitor-dusk.rules
module='i2c-dev'
rule='SUBSYSTEM=="i2c-dev", KERNEL=="i2c-[0-9]*", ATTRS{class}=="0x03*", TAG+="uaccess"'
app="$HOME/.local/share/monitor-dusk"
unit="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/monitor-dusk.service"
from=
config="${XDG_CONFIG_HOME:-$HOME/.config}/monitor-dusk/config.json"

stop() { printf '\n%s\n' "$@" >&2; exit 1; }

yes_no() {  # question, default. Reads the keyboard, because stdin may be this script.
  local answer
  read -rp "$1" answer </dev/tty || stop 'Stopped.'
  [[ "${answer:-$2}" == [yY]* ]]
}

package_command() {  # distribution names, closest first
  local id
  for id in "$@"; do
    case "$id" in
      debian|ubuntu) echo 'sudo apt install python3 python3-gi gir1.2-gtk-3.0 librsvg2-common'; return ;;
      fedora|rhel) echo 'sudo dnf install python3 python3-gobject gtk3 librsvg2'; return ;;
      arch) echo 'sudo pacman -S --needed python python-gobject gtk3 librsvg'; return ;;
      suse|opensuse*) echo 'sudo zypper install python3 python3-gobject python3-gobject-Gdk typelib-1_0-Gtk-3_0 gdk-pixbuf-loader-rsvg'; return ;;
    esac
  done
}

missing() {
  local ids how
  ids=$(. /etc/os-release 2>/dev/null; echo "${ID:-} ${ID_LIKE:-}")
  # shellcheck disable=SC2086
  how=$(package_command $ids)
  stop "$1" "${how:+Install what it needs, then run this again:

  $how}" 'Nothing was installed.'
}

check() {
  [ "$(id -u)" -ne 0 ] || stop 'Run this as your normal user, not as root or with sudo.'
  { : </dev/tty; } 2>/dev/null || stop 'This asks a few questions, so it needs a terminal window.'
  command -v systemctl >/dev/null && [ -d /run/systemd/system ] ||
    stop 'monitor-dusk needs a Linux system that runs systemd.'
  command -v python3 >/dev/null || missing 'Python 3 is missing.'
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || stop 'Python 3.9 or newer is needed.'
  # The window needs GTK 3, and an SVG reader to draw the curve.
  python3 - 2>/dev/null <<'T' || missing 'GTK 3 for Python, or its SVG support, is missing.'
import gi
gi.require_version('Gtk', '3.0')
from gi.repository import GdkPixbuf, Gtk
loader = GdkPixbuf.PixbufLoader()
loader.write(b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"><circle r="3"/></svg>')
loader.close()
T
}

fetch() {  # leaves the files in $from
  local here file
  here=${BASH_SOURCE[0]:-}
  if [ -n "$here" ] && [ -f "$(dirname "$here")/monitor_dusk.py" ]; then
    from=$(cd "$(dirname "$here")" && pwd)  # a clone
    return
  fi
  from=$(mktemp -d)
  trap 'rm -rf "$from"' EXIT
  for file in "${files[@]}"; do
    if command -v curl >/dev/null; then
      curl -fsSL "$source_url/$file" -o "$from/$file"
    else
      wget -qO "$from/$file" "$source_url/$file"
    fi || stop 'The download failed. Check your connection and run this again.' 'Nothing was changed.'
  done
}

allow() {
  [ "$(cat "$modules" 2>/dev/null)" != "$module" ] || [ "$(cat "$rules" 2>/dev/null)" != "$rule" ] || return 0
  command -v sudo >/dev/null || stop 'sudo is needed for one step, and it is missing.' 'Nothing was installed.'
  cat <<T

Permission to reach the monitor

Linux normally lets only administrators change a monitor's own settings.
This step needs your password once. It adds two small files:

  $modules
    loads the i2c-dev kernel module at startup
  $rules
    lets the logged-in user use the graphics card's monitor control lines

After that, any program you run can change monitor settings such as
brightness and colour. "monitor-dusk uninstall" removes both files.

T
  yes_no 'Allow this? y/n: ' n || stop 'Nothing was installed.'
  echo "$module" | sudo tee "$modules" >/dev/null
  echo "$rule" | sudo tee "$rules" >/dev/null
  sudo modprobe i2c-dev
  sudo udevadm control --reload
  sudo udevadm trigger --subsystem-match=i2c-dev
  sudo udevadm settle
}

copy() {
  mkdir -p "$app" "$HOME/.local/bin"
  install -m 755 "$from/monitor_dusk.py" "$app/monitor_dusk.py"
  install -Dm 644 "$from/monitor-dusk-symbolic.svg" \
    "$HOME/.local/share/icons/hicolor/scalable/apps/monitor-dusk-symbolic.svg"
  ln -sf "$app/monitor_dusk.py" "$HOME/.local/bin/monitor-dusk"
}

register() {
  mkdir -p "$(dirname "$unit")" "$HOME/.local/share/applications"
  cat > "$unit" <<T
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
  systemctl --user daemon-reload
}

main() {
  local command=monitor-dusk
  echo 'Monitor Dusk'
  echo 'A night light that uses the monitor'\''s own colour controls.'
  check
  fetch
  allow
  # shellcheck disable=SC2088  # shown to the user, not run
  [[ ":$PATH:" == *":$HOME/.local/bin:"* ]] || command='~/.local/bin/monitor-dusk'

  # The service file is written last, so having both means an earlier install was finished.
  if [ -f "$unit" ] && [ -f "$config" ]; then
    copy
    register
    systemctl --user try-restart monitor-dusk
    printf '\n%s\n' 'Updated. Your settings and the start at login choice are unchanged.'
    return
  fi

  systemctl --user stop monitor-dusk 2>/dev/null || true
  copy
  python3 "$app/monitor_dusk.py" setup </dev/tty ||
    stop 'Setup is not finished. Run the installer again to retry.' "To remove everything instead: $command uninstall"
  register
  echo
  if yes_no 'Start it automatically when you log in? y/n [y]: ' y; then
    systemctl --user --quiet enable monitor-dusk
  else
    systemctl --user --quiet disable monitor-dusk 2>/dev/null || true
  fi
  systemctl --user start monitor-dusk
  cat <<T

Done. Monitor Dusk is running.

  Adjust   open Monitor Dusk from the app menu, or click the moon if your top bar shows it
  Update   run the installer again
  Remove   $command uninstall
T
}

main "$@"
