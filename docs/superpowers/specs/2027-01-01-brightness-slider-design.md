# Brightness slider

**Why:** set the screen's brightness from the Dusk window instead of the monitor's buttons.

**Approaches:** always active (chosen: simple, what people expect) or night-only
(automatic, but the slider does nothing visible by day). Hardware backlight only
(DDC/CI 0x10), never software dimming, so blacks stay black.

**Behaviour**
- Above Intensity and Warmth, 0-100, scaled to the monitor's own maximum.
- Works in every mode. Not saved and not restored: the monitor remembers it, and
  Dusk never overrides its buttons.
- Shows the monitor's current value when the window opens.
- Sets every monitor switched on in Dusk that supports it. Greyed out if none do.

**Builder's call:** the window writes directly from a worker thread. The service
isn't involved, so the slider also works while it is stopped.
