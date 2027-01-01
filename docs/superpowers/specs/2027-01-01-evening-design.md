# Fade, night dimming, scroll, quieter retries, brightness-only monitors, releases

- **Fade:** night strength is the share of the last 30 minutes that was night. It needs
  no stored state, so a restart mid-fade continues where it was. On and Off are immediate.
- **Night dimming:** a slider, 0 = off (default), a percentage of the day's brightness.
  The day value is saved before the first change and restored at sunrise, on stop, and
  after a crash. If the monitor reports a value Dusk didn't send, you changed it: Dusk
  leaves it alone until the night is over or the dimming slider moves.
  Considered: a separate night brightness level (doesn't follow changes to the day level).
- **Scroll on the moon:** 5% a step. GNOME sends the opposite sign. Checked in the source:
  COSMIC forwards it.
- **Retries:** logged once per outage, spaced 15 s to 60 s.
- **Brightness-only monitors:** can be switched on; the service skips their colours.
- **Control lines:** every exchange takes a file lock, since the service, the window and
  the scroll wheel can all use them.
- **Releases:** pushing a `v*` tag runs the tests and publishes the files the installer uses.

## Layout (2027-01-01)

Brightness stands alone because it always applies; Intensity, Warmth and Dimming sit under
"At night". Time and city share a line, and monitors and options share one list.
