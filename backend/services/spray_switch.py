"""
One-click spraying ON / OFF / AUTO on every farm, without typing a setpoint.
A HAND-OFF-AUTO selector for the spray pump.

The lever is the spray band: the pump engages above its high setpoint and
releases below its low. Where that band lives differs by farm:

  Kampot, Kep  relay 3's P5/P6, sent through Node-RED (Setpoint Programming,
               and the pump guard's lockout).
  PP Campus    zone 2 (CH2 Spraying) of the controller's six-value setpoint
               object, published over MQTT (Auto Setpoints). Every publish
               carries all six, so the other five are filled from what the
               controller is known to run, exactly as the Auto Setpoints panel
               does, and never guessed.

The three modes, the same everywhere:

  ON    band far BELOW any greenhouse temperature: the pump sprays now,
        whatever the temperature, until someone presses OFF or AUTO.
  OFF   band far ABOVE any greenhouse temperature: the pump never sprays.
  AUTO  the farm's normal band (remembered): sprays when hot, as designed.

ON runs until stopped, by the user's choice (2026-12-21). Where the dry-run
guard is enabled (Kampot) it still watches it like any spray: past
its spray limit (config.max_spray_minutes, 1 min at Kampot) with no cooling
and no humidity rise it is treated as an empty tank and locked out. That is the protection working, not a fault, and the lockout then
restores the normal band, never the ON band. Kep and campus have no guard, so
nothing stops a forgotten ON there; the Control page says so.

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
# 21, not higher: campus's normal spray band is around 25-26 °C.
ON_UPTO_C = 21.0

MODES = ("on", "off", "auto")

CAMPUS = "campus"
CAMPUS_ZONE = 2                                  # CH2 Spraying
_CAMPUS_KEYS = {1: ("temp_low1", "temp_high1"),
                2: ("temp_low2", "temp_high2"),
                3: ("hum_low3",  "hum_high3")}

_DATA = os.path.join(os.path.dirname(__file__), "..", "data")
_PATH = os.path.join(_DATA, "spray_switch.json")
_CAMPUS_REPORTED = os.path.join(_DATA, "campus_reported.json")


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
    return farm_id in config.FARMS


def protected(farm_id: str) -> bool:
    """Whether the dry-run guard watches this farm's pump (Kampot only today)."""
    return bool((config.DRY_RUN_PROTECTION.get(farm_id) or {}).get("enabled"))


def _ts(iso: str | None) -> float:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return float("-inf")


def campus_known() -> tuple[dict[str, float], bool]:
    """
    The six values the campus controller should be running: per zone, the
    newer of its own report (campus_reported.json, written by the MQTT bridge)
    and this dashboard's last send. Same rule as CampusSetpointPanel's
    knownValues(). Returns (values, any_zone_unknown).
    """
    stored = setpoint_service.get(CAMPUS)
    try:
        with open(_CAMPUS_REPORTED) as f:
            device = json.load(f).get("relay_setpoints") or {}
    except (FileNotFoundError, json.JSONDecodeError):
        device = {}
    dv, dat = device.get("values") or {}, device.get("reported_at")

    values: dict[str, float] = {}
    unknown = False
    for zone, (lk, hk) in _CAMPUS_KEYS.items():
        sent = stored.get(str(zone))
        if lk in dv and hk in dv and (not sent or _ts(dat) > _ts(sent.get("updated_at"))):
            values[lk], values[hk] = float(dv[lk]), float(dv[hk])
        elif sent:
            values[lk], values[hk] = float(sent["low"]), float(sent["high"])
        else:
            unknown = True
    return values, unknown


def _current_band(farm_id: str) -> dict | None:
    """The spray band this farm's controller is running now, as best known."""
    if farm_id == CAMPUS:
        values, _ = campus_known()
        lk, hk = _CAMPUS_KEYS[CAMPUS_ZONE]
        return {"low": values[lk], "high": values[hk]} if lk in values else None
    return setpoint_service.get(farm_id).get(str(RELAY))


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
    current = _current_band(farm_id)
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


def campus_values_sent(values: dict[str, float]) -> None:
    """Auto Setpoints sent all six: remember CH2's band as normal if it is one."""
    lk, hk = _CAMPUS_KEYS[CAMPUS_ZONE]
    remember_normal(CAMPUS, values[lk], values[hk])


def state(farm_id: str) -> dict[str, Any]:
    """Current mode ("on" | "off" | "auto"), who set it and when, and the normal band."""
    band = _current_band(farm_id)
    rec = _load().get(farm_id, {})
    mode = mode_of(band)
    same = rec.get("mode") == mode
    return {
        "mode":      mode,
        "band":      band,       # the spray band the controller is running
        "normal":    normal_band(farm_id),
        "protected": protected(farm_id),
        # Minutes the pump may run with no sign of water before the guard acts.
        "guard_minutes": config.max_spray_minutes(farm_id),
        # Where the band lives, for the UI's wording: R3 or CH2.
        "channel":   "CH2" if farm_id == CAMPUS else "R3",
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
        where = ("CH2 in Auto Setpoints" if farm_id == CAMPUS
                 else "R3 in Setpoint Programming")
        raise ValueError(f"The farm's normal spray setpoint is not known yet. "
                         f"Send it once ({where}), then these buttons work.")
    low, high = {"on": ON_BAND, "off": OFF_BAND,
                 "auto": (normal["low"], normal["high"])}[mode]
    preview = os.getenv("SPRAY_SWITCH_PREVIEW", "").lower() == "true"

    if farm_id == CAMPUS:
        values, unknown = campus_known()
        if unknown:
            # The publish must carry all six; a zone nobody knows would go out
            # as a guess and change a channel nobody asked to change.
            raise ValueError("Not every campus channel's setpoint is known yet. "
                             "Set each one once in Auto Setpoints, then these buttons work.")
        lk, hk = _CAMPUS_KEYS[CAMPUS_ZONE]
        values[lk], values[hk] = low, high
        if preview:
            print("[SpraySwitch] PREVIEW: not published to MQTT")
        else:
            from services import mqtt_publish_service
            mqtt_publish_service.publish(config.CAMPUS_SETPOINT_TOPIC, values)
        for zone, (zl, zh) in _CAMPUS_KEYS.items():
            setpoint_service.save(CAMPUS, zone, values[zl], values[zh])
    elif preview:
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
    return ("Spraying is switched ON by hand"
            + (f" by {s['by']}" if s.get("by") else "")
            + " on the Control page (switch to Auto to stop).")
