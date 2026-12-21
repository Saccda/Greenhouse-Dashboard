"""
One-click spraying ON / OFF / AUTO for Kampot and Kep, without typing a
setpoint. A HAND-OFF-AUTO selector for the spray pump.

Their controller has no direct relay command. The spray pump (relay 3)
engages above its high setpoint (P6) and releases below its low (P5), so the
only lever is that band, the same one Setpoint Programming sends and the pump
guard uses for a lockout:

  ON    band far BELOW any greenhouse temperature: the pump sprays now,
        whatever the temperature, until someone presses OFF or AUTO.
  OFF   band far ABOVE any greenhouse temperature: the pump never sprays.
  AUTO  the farm's normal band (remembered): sprays when hot, as designed.

ON runs until stopped, by the user's choice (2026-12-21). The dry-run guard
still watches it like any spray: past MAX_SPRAY_MINUTES with no cooling it is
treated as an empty tank and locked out. That is the protection working, not
a fault, and the lockout then restores the normal band, never the ON band.

The switch and Setpoint Programming share one truth, R3's band, so they can
never disagree: the mode is read from the band last sent, however it got
there (P5 at or above OFF_FROM_C is OFF, P6 at or below ON_UPTO_C is ON,
anything between is AUTO); a value sent from Setpoint Programming in AUTO
becomes the new normal; and Setpoint Programming locks R3 in ON or OFF so a
stale value cannot quietly undo the switch.

Who switched and when is kept for the Control page and the alerts: a pump
switched OFF and forgotten is the same silent failure as a forgotten lockout,
so "hot but not spraying" still fires and says who switched it off.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

import config
from services import setpoint_service

RELAY = 3
ON_BAND = (20.0, 20.1)      # below anything the greenhouse reaches; the UI's 20 min
OFF_BAND = (44.5, 45.0)     # above the lockout band (40.5-41) and the UI's 45 max
# Real bands sit around 35-36 °C; the hottest reading on record is 37.6 °C and
# the greenhouse does not fall to 25 °C in the day. So a P5 at 40 or above can
# never spray (OFF), and a P6 at 25 or below sprays all day (ON), whether set
# by this switch, the lockout, or typed by hand the old way.
OFF_FROM_C = 40.0
ON_UPTO_C = 25.0

MODES = ("on", "off", "auto")

_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "spray_switch.json")


def _load() -> dict:
    try:
        with open(_PATH) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _write(data: dict) -> None:
    os.makedirs(os.path.dirname(_PATH), exist_ok=True)
    with open(_PATH, "w") as f:
        json.dump(data, f, indent=2)


def supported(farm_id: str) -> bool:
    """Kampot and Kep only. Campus has its own direct ON/OFF per channel."""
    return farm_id in config.FARMS and farm_id != "campus"


def is_off(band: dict | None) -> bool:
    """This band can never make the pump spray (OFF, a lockout, or typed high)."""
    return bool(band) and band.get("low") is not None and float(band["low"]) >= OFF_FROM_C


def is_on(band: dict | None) -> bool:
    """This band makes the pump spray regardless of temperature (ON, or typed low)."""
    return bool(band) and band.get("high") is not None and float(band["high"]) <= ON_UPTO_C


def is_manual(band: dict | None) -> bool:
    """
    ON or OFF: not the farm's real on-point, so nothing should measure "hot"
    against it, remember it as normal, or restore it after a lockout.
    """
    return is_off(band) or is_on(band)


def mode_of(band: dict | None) -> str:
    return "off" if is_off(band) else "on" if is_on(band) else "auto"


def normal_band(farm_id: str) -> dict | None:
    """The band AUTO uses: the one in force now, or the last one before ON/OFF."""
    current = setpoint_service.get(farm_id).get(str(RELAY))
    if current and not is_manual(current):
        return {"low": current["low"], "high": current["high"]}
    return _load().get(farm_id, {}).get("normal")


def remember_normal(farm_id: str, low: float, high: float) -> None:
    """
    Note an R3 band sent from Setpoint Programming as the farm's normal one,
    unless it is itself an ON or OFF band. Then a band typed by hand the old
    way still leaves AUTO something to go back to.
    """
    if is_manual({"low": low, "high": high}):
        return
    data = _load()
    data.setdefault(farm_id, {})["normal"] = {"low": low, "high": high}
    _write(data)


def state(farm_id: str) -> dict[str, Any]:
    """Current mode ("on" | "off" | "auto"), who set it and when, and the normal band."""
    band = setpoint_service.get(farm_id).get(str(RELAY))
    rec = _load().get(farm_id, {})
    mode = mode_of(band)
    same = rec.get("mode") == mode
    return {
        "mode":   mode,
        "band":   band,          # what the controller was last sent for R3
        "normal": normal_band(farm_id),
        # Only meaningful for the mode it was recorded with: an AUTO that came
        # from typing a value in Setpoint Programming has no "by".
        "by":     rec.get("by") if same else None,
        "at":     rec.get("at") if same else None,
    }


def set_mode(farm_id: str, mode: str, username: str) -> dict[str, Any]:
    """
    Send the band for `mode` to the controller. Raises ValueError for a request
    that cannot be met (unknown mode, locked out, no normal band to return to)
    and whatever the Node-RED call raises if the send fails, in which case
    nothing is recorded.
    """
    from services import pump_guard, telegram_service   # pump_guard imports this module

    if mode not in MODES:
        raise ValueError(f"Unknown mode '{mode}'")
    if pump_guard.state(farm_id):
        raise ValueError("The pump is locked out because the tank ran dry. "
                         "Check the tank and release the lockout first.")

    normal = normal_band(farm_id)
    if not normal:
        # Refused for ON and OFF too: leaving AUTO with nothing to come back to
        # would strand the pump until someone types a band by hand.
        raise ValueError("The farm's normal spray setpoint is not known yet. "
                         "Send it once in Setpoint Programming (R3), then this switch works.")
    low, high = {"on": ON_BAND, "off": OFF_BAND,
                 "auto": (normal["low"], normal["high"])}[mode]

    if os.getenv("SPRAY_SWITCH_PREVIEW", "").lower() == "true":
        # Local preview only: no controller to talk to, so record the band as
        # if it had been sent. Never set this on the lab desktop.
        setpoint_service.save(farm_id, RELAY, low, high)
        print("[SpraySwitch] PREVIEW: not sent to Node-RED")
    else:
        pump_guard._send_setpoint(farm_id, RELAY, low, high)

    data = _load()
    rec = data.setdefault(farm_id, {})
    rec["normal"] = normal
    rec.update(mode=mode, by=username, at=datetime.now(timezone.utc).isoformat())
    _write(data)

    name = config.FARMS[farm_id].get("display_name", farm_id)
    what = {
        "on":   "ON — spraying now by hand, until switched to Off or Auto",
        "off":  "OFF — will not spray, however hot",
        "auto": f"to AUTO — sprays when above {high} °C",
    }[mode]
    telegram_service.send_farm(farm_id, f"💧 *Spraying switched {what}*\nFarm: {name}\nBy: {username}")
    print(f"[SpraySwitch] {farm_id}: {mode} by {username} ({low}–{high})")
    return state(farm_id)


def hand_note(farm_id: str) -> str:
    """One line for spray alerts while ON by hand, so a long run is understood."""
    if not supported(farm_id):
        return ""
    s = state(farm_id)
    if s["mode"] != "on":
        return ""
    return ("✋ Spraying is switched ON by hand"
            + (f" by {s['by']}" if s.get("by") else "")
            + " on the Control page (switch to Auto to stop).")
