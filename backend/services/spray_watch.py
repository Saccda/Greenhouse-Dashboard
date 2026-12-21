"""
"Hot but not spraying" — notice a farm that should be spraying and is not.

Every other spray check in this system looks at what the pump DID: ran too
long, ran dry. None of them can see a pump that does nothing at all, and doing
nothing is exactly what a stuck lockout, a setpoint that never landed, a dead
relay or a cut wire all look like. Kampot went more than 30 days without one
spray in Nov–Dec 2026, peaking above 36 °C on 17 of those days, and nothing
said so.

The test is deliberately about the outcome rather than any one cause:

    the greenhouse has stayed above the pump's on-point for a while
    AND the pump relay has not closed once in that time.

A working pump closes its relay as soon as the temperature passes its high
setpoint, so "hot and silent" cannot happen while everything is working.

Two pieces:
    threshold(farm)   the temperature above which the pump must be running
    evaluate(...)     pure function over raw samples, so it can be tested
                      without InfluxDB
    check_now(farm)   evaluate() over the last N minutes of live data
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pandas as pd

import config
from services import influxdb_service as db
from services import pump_guard, setpoint_service, spray_switch


def threshold(farm_id: str) -> tuple[float | None, str | None]:
    """
    (temperature °C, source) above which this farm's pump should be spraying.

    source is "setpoint" when it comes from the spray band last sent to the
    controller, "config" when it falls back to SPRAY_WATCH's fixed number, and
    None when this farm is not watched at all.

    While a lockout is active the stored setpoint IS the lockout band
    (40.5–41 °C), which is the very thing being detected, so the band from
    before the lockout is used instead. A stored band at or above the lockout
    level is treated the same way: it is a lockout band left behind, not the
    farm's real on-point.
    """
    cfg = config.SPRAY_WATCH.get(farm_id)
    if not cfg:
        return None, None

    lock = pump_guard.state(farm_id)
    band = (lock or {}).get("previous") if lock else \
        setpoint_service.get(farm_id).get(str(cfg["relay"]))
    # Switched ON or OFF by hand: that band is not the on-point either.
    if spray_switch.is_manual(band):
        band = spray_switch.normal_band(farm_id)

    lockout_low = (config.DRY_RUN_PROTECTION.get(farm_id) or {}).get("lockout_low", float("inf"))
    if band and band.get("high") is not None and float(band["high"]) < lockout_low:
        return round(float(band["high"]) + cfg["margin_c"], 2), "setpoint"

    fallback = cfg.get("fallback_above_c")
    return (float(fallback), "config") if fallback is not None else (None, None)


def evaluate(
    df: pd.DataFrame,
    spray_field: str,
    above_c: float,
    minutes: float,
    now: datetime,
) -> dict[str, Any]:
    """
    Decide "hot but not spraying" from raw samples.

    df has [time, field, value] rows for "temperature" and the spray field,
    covering roughly the last `minutes`. Active only when ALL of:

      * the temperature samples span most of the window, so a farm that just
        came back online is not judged on five minutes of data
      * at least 80 % of them are above the line (one cloud dipping it below
        for a sample must not reset the clock)
      * the pump relay did not read 1 even once

    Not active when there is too little data: an offline farm is the offline
    alert's job, not this one's.
    """
    result = {"active": False, "temp_now": None, "hot_share": None,
              "above_c": above_c, "minutes": minutes, "reason": None}

    if df is None or df.empty:
        result["reason"] = "no data"
        return result

    since = now - timedelta(minutes=minutes)
    df = df[df["time"] >= since]
    temps = df[df["field"] == "temperature"].sort_values("time")
    pump  = df[df["field"] == spray_field]

    if len(temps) < 3:
        result["reason"] = "too few temperature samples"
        return result

    span_min = (temps["time"].iloc[-1] - temps["time"].iloc[0]).total_seconds() / 60
    result["temp_now"] = float(temps["value"].iloc[-1])
    if span_min < minutes * 0.75:
        result["reason"] = f"only {span_min:.0f} min of data"
        return result

    hot_share = float((temps["value"] > above_c).mean())
    result["hot_share"] = round(hot_share, 2)
    pump_ran = (not pump.empty) and bool((pump["value"] >= 1).any())

    if pump_ran:
        result["reason"] = "pump ran"
    elif hot_share < 0.8:
        result["reason"] = "not hot enough for long enough"
    else:
        result["active"] = True
    return result


def check_now(farm_id: str) -> dict[str, Any]:
    """
    evaluate() over live data for this farm.

    Returns inactive, with a reason, while the pump is locked out: the lockout
    has its own daily reminder that names the cause, and two alerts for one
    problem is how people learn to ignore both.
    """
    above_c, source = threshold(farm_id)
    if above_c is None:
        return {"active": False, "reason": "not watched", "above_c": None}
    if pump_guard.state(farm_id):
        return {"active": False, "reason": "pump is locked out", "above_c": above_c}

    cfg = config.SPRAY_WATCH[farm_id]
    field = config.FARM_SPRAY_FIELD.get(farm_id, "relay3")
    measurement = config.FARMS[farm_id]["measurement"]
    df = db.get_raw_fields(measurement, ["temperature", field],
                           time_range=f"-{int(cfg['minutes']) + 2}m")
    res = evaluate(df, field, above_c, cfg["minutes"], datetime.now(config.TIMEZONE))
    res["source"] = source
    return res
