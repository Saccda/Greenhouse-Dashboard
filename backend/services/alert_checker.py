"""
Periodic alert checker — called every N minutes by APScheduler.

Connectivity-aware design
──────────────────────────
The farm uses intermittent internet (rural location). Two separate thresholds:

  DATA_STALE_MINUTES    (default 15) — UI shows "offline" banner.
  OFFLINE_ALERT_MINUTES (default 30) — Telegram fires; brief drops are silently
                                        absorbed, not spammed to the team.

Alert durations exclude offline gaps so a 2-hour internet drop does not make
a 30-minute temperature alert look like it lasted 2.5 hours.

State per alert key (temperature_kampot, humidity_kep, …):
  inactive → active   : send ALERT, record start + farm's current offline gap total
  active   → active   : send REMINDER, at most once per
                        config.REMINDER_EVERY_MINUTES[type] (every cycle
                        for types not listed, e.g. a pump running dry)
  active   → inactive : send RESOLVED with effective duration (wall time − offline gap)
"""
from __future__ import annotations

import threading
from datetime import datetime, time as dtime
from typing import Any

import config
from services import influxdb_service as db
from services import spray_analysis
from services import telegram_service as telegram
from services import alert_log_service as alert_log
from services import pump_guard
from services import spray_watch
from services import spray_switch
from services import settings_service


# ── Runtime state ─────────────────────────────────────────────────────────

# Alert lifecycle
_active:            dict[str, datetime] = {}   # key → time first became active
_active_farm:       dict[str, str]      = {}   # key → farm_id (for gap bookkeeping)
_active_type:       dict[str, str]      = {}   # key → alert_type (for maintenance-window auto-resolve)
_alert_gap_start:   dict[str, float]    = {}   # key → farm's offline total when alert started
_last_notified:     dict[str, datetime] = {}   # key → last alert/reminder actually sent
_owner_told:        set[str]            = set()  # spray keys whose owner was asked to check the tank

# Per-farm connectivity tracking
_farm_offline_since: dict[str, datetime] = {}  # farm_id → when it went offline (absent = online)
_farm_total_offline: dict[str, float]    = {}  # farm_id → cumulative offline minutes (lifetime)

# History for the live UI (last 50 entries, resets on restart)
_history: list[dict[str, Any]] = []


# ── Maintenance window ────────────────────────────────────────────────────

def _in_maintenance_window() -> bool:
    """
    Return True when the current local time falls inside the configured
    hardware-shutdown window (MAINTENANCE_START → MAINTENANCE_END).
    Handles overnight ranges, e.g. 16:00 → 06:00.
    """
    now   = datetime.now(config.TIMEZONE).time()
    start = dtime.fromisoformat(config.MAINTENANCE_START)
    end   = dtime.fromisoformat(config.MAINTENANCE_END)
    if start <= end:
        return start <= now < end          # same-day range
    return now >= start or now < end       # overnight range


# ── Connectivity helpers ──────────────────────────────────────────────────

def _track_connectivity(farm_id: str, is_online: bool) -> None:
    """
    Call at the top of every check cycle BEFORE the early return for offline.
    Maintains the per-farm offline accumulator and accumulates gap minutes into
    any alert that was active during a connectivity gap.
    """
    was_offline = farm_id in _farm_offline_since

    if not is_online:
        if not was_offline:
            _farm_offline_since[farm_id] = datetime.now(config.TIMEZONE)
    else:
        if was_offline:
            # Farm just came back online — accumulate the gap into the farm total.
            # Per-alert gaps are computed lazily in _effective_duration as:
            #   farm_total_now - farm_total_at_alert_start
            # so no per-alert update is needed here.
            gap = (datetime.now(config.TIMEZONE) - _farm_offline_since[farm_id]).total_seconds() / 60
            _farm_total_offline[farm_id] = _farm_total_offline.get(farm_id, 0.0) + gap
            del _farm_offline_since[farm_id]


def _farm_current_gap(farm_id: str) -> float:
    """Offline minutes already accumulated for this farm (does not include ongoing gap)."""
    return _farm_total_offline.get(farm_id, 0.0)


# ── Alert lifecycle helpers ───────────────────────────────────────────────

def _since(key: str) -> float:
    """Wall-clock minutes since alert `key` first became active."""
    start = _active.get(key)
    if start is None:
        return 0.0
    return (datetime.now(config.TIMEZONE) - start).total_seconds() / 60


def _effective_duration(key: str) -> tuple[float, float]:
    """
    Return (effective_minutes, gap_minutes).
    effective_minutes = wall-clock time minus offline gaps (what to show/store).
    gap_minutes       = total offline gap subtracted (shown as a note in the log).
    """
    wall      = _since(key)
    farm_id   = _active_farm.get(key, "")
    gap_accum = _farm_current_gap(farm_id) - _alert_gap_start.get(key, 0.0)

    # Also include any ongoing offline period that hasn't closed yet
    if farm_id in _farm_offline_since:
        ongoing = (datetime.now(config.TIMEZONE) - _farm_offline_since[farm_id]).total_seconds() / 60
        gap_accum += ongoing

    gap_accum = max(0.0, gap_accum)
    return max(0.0, wall - gap_accum), gap_accum


def _record(
    farm_id:      str,
    alert_type:   str,
    event:        str,
    message:      str,
    sensor_value: float | None = None,
    threshold:    float | None = None,
    duration_min: float | None = None,
    gap_minutes:  float | None = None,
) -> None:
    """Write to in-memory history and persist to SQLite."""
    _history.insert(0, {
        "farm":         farm_id,
        "type":         alert_type,
        "event":        event,
        "sensor_value": sensor_value,
        "threshold":    threshold,
        "duration_min": duration_min,
        "gap_minutes":  gap_minutes,
        "message":      message,
        "timestamp":    datetime.now(config.TIMEZONE).isoformat(),
    })
    del _history[50:]

    try:
        alert_log.log_alert(
            farm_id      = farm_id,
            alert_type   = alert_type,
            event        = event,
            sensor_value = sensor_value,
            threshold    = threshold,
            duration_min = duration_min,
            gap_minutes  = gap_minutes,
            message      = message,
        )
    except Exception as exc:
        print(f"[AlertChecker] DB log failed: {exc}")


def _handle(
    key:          str,
    farm_id:      str,
    alert_type:   str,
    is_active:    bool,
    alert_msg:    str,
    reminder_msg: str,
    resolved_msg: str,
    sensor_value: float | None = None,
    threshold:    float | None = None,
) -> None:
    """
    Core state machine.
    Sends the right message, updates _active, and records the event.
    Durations on resolved events exclude connectivity gaps.

    The log record is always written, independent of whether the Telegram
    send succeeded — the log is the system's record of what it detected,
    not a receipt of notification delivery. `send_message` returns False
    if delivery fails to even one configured chat ID (multiple IDs are
    supported, comma-separated), which must never cause the event itself
    to go unrecorded.
    """
    if is_active:
        if key not in _active:
            _active[key]          = datetime.now(config.TIMEZONE)
            _active_farm[key]     = farm_id
            _active_type[key]     = alert_type
            _alert_gap_start[key] = _farm_current_gap(farm_id)
            _last_notified[key]   = _active[key]
            sent = telegram.send_farm(farm_id, alert_msg)
            _record(farm_id, alert_type, "alert", alert_msg, sensor_value, threshold)
            print(f"[AlertChecker] ALERT: {key} (value={sensor_value}, telegram_sent={sent})")
        else:
            effective, _ = _effective_duration(key)
            # Paced, and only logged when actually sent: the log used to hold
            # a reminder row per 5-minute cycle, burying the events that matter.
            every = config.REMINDER_EVERY_MINUTES.get(alert_type, 0)
            last  = _last_notified.get(key, _active[key])
            if every and (datetime.now(config.TIMEZONE) - last).total_seconds() / 60 < every:
                return
            _last_notified[key] = datetime.now(config.TIMEZONE)
            sent = telegram.send_farm(farm_id, reminder_msg)
            _record(farm_id, alert_type, "reminder", reminder_msg, sensor_value, threshold)
            print(f"[AlertChecker] REMINDER: {key} ({effective:.0f} min effective, telegram_sent={sent})")
    else:
        if key in _active:
            effective, gap = _effective_duration(key)
            del _active[key]
            _active_farm.pop(key, None)
            _active_type.pop(key, None)
            _alert_gap_start.pop(key, None)
            _last_notified.pop(key, None)
            sent = telegram.send_farm(farm_id, resolved_msg)
            _record(farm_id, alert_type, "resolved", resolved_msg,
                    sensor_value, threshold, effective, gap if gap > 0 else None)
            print(f"[AlertChecker] RESOLVED: {key} ({effective:.0f} min effective, {gap:.0f} min gap, telegram_sent={sent})")


def _ask_owner_to_check_tank(key: str, farm_id: str, alert_type: str) -> bool:
    """
    "Empty tank" is a guess from temperature; nobody here can see the water.
    Ask the farm owner, who can, to go and look: once per spray episode, in
    Khmer (farmer_weekly.tell_owner_check_tank). The caller clears the key
    when the episode ends. Returns True when a message went out.
    """
    if alert_type != "empty_tank" or key in _owner_told:
        return False
    _owner_told.add(key)
    try:
        from services import farmer_weekly      # local: farmer_weekly imports pump_guard
        sent = farmer_weekly.tell_owner_check_tank(farm_id)
        print(f"[AlertChecker] {farm_id}: owner asked to check the tank (sent={sent})")
        return sent
    except Exception as exc:
        print(f"[AlertChecker] Owner tank message failed for {farm_id}: {exc}")
        return False


def _force_resolve_farm(farm_id: str, reason: str) -> None:
    """
    Close out any temperature/humidity/spray alert still open for this farm
    the moment it enters the nightly maintenance shutdown.

    Without this, an alert active at shutdown just sits in `_active` and
    resumes the next morning as a "still active" reminder whose duration
    spans two calendar days — which both re-notifies the same episode
    across the overnight gap and makes the alert log useless for per-day
    analysis (one row that looks like it lasted from yesterday afternoon
    to this morning, instead of two clean, bounded episodes).
    No Telegram message is sent for this — it's a bookkeeping close, not
    a detected event; the next real check cycle will send a fresh ALERT
    on its own if the condition is still true once the farm is back online.
    """
    for kind in ("temperature", "humidity", "spray_long", "not_spraying"):
        key = f"{kind}_{farm_id}"
        if key not in _active:
            continue
        alert_type    = _active_type.get(key, kind)
        effective, gap = _effective_duration(key)
        del _active[key]
        _active_farm.pop(key, None)
        _active_type.pop(key, None)
        _alert_gap_start.pop(key, None)
        _last_notified.pop(key, None)
        _record(
            farm_id, alert_type, "resolved",
            f"Auto-resolved: {reason} (active {effective:.0f} min before shutdown)",
            None, None, effective, gap if gap > 0 else None,
        )
        print(f"[AlertChecker] AUTO-RESOLVED ({reason}): {key} ({effective:.0f} min effective)")


# ── Public API ────────────────────────────────────────────────────────────

def get_history() -> list[dict]:
    return list(_history)


def get_status() -> dict:
    active_now = {}
    for k, start in _active.items():
        effective, gap = _effective_duration(k)
        active_now[k] = {
            "since":              start.isoformat(),
            "wall_minutes":       round(_since(k), 1),
            "effective_minutes":  round(effective, 1),
            "offline_gap_minutes": round(gap, 1),
        }
    return {
        "telegram_configured":       telegram.is_configured(),
        "check_interval_minutes":    config.ALERT_CHECK_INTERVAL_MINUTES,
        "offline_alert_minutes":     config.OFFLINE_ALERT_MINUTES,
        "maintenance_window":        f"{config.MAINTENANCE_START} – {config.MAINTENANCE_END}",
        "in_maintenance_window":     _in_maintenance_window(),
        "temp_warn_threshold":       config.DEFAULT_TEMP_WARN,
        "hum_warn_threshold":        config.DEFAULT_HUM_WARN,
        "max_spray_minutes":         config.MAX_SPRAY_MINUTES,
        "max_spray_minutes_by_farm": dict(config.MAX_SPRAY_MINUTES_BY_FARM),
        "spray_check_interval_minutes": config.SPRAY_CHECK_INTERVAL_MINUTES,
        "min_temp_drop_after_spray": config.MIN_TEMP_DROP_AFTER_SPRAY,
        "min_hum_rise_after_spray":  config.MIN_HUM_RISE_AFTER_SPRAY,
        "active_alerts":             active_now,
    }


# ── Per-farm check ────────────────────────────────────────────────────────

def _check_farm(farm_id: str) -> None:
    farm        = config.FARMS.get(farm_id)
    measurement = farm["measurement"]
    farm_name   = farm["display_name"]
    now_str     = datetime.now(config.TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")

    try:
        readings = db.get_latest_readings(measurement, config.FARM_FIELDS[farm_id])
    except Exception as exc:
        print(f"[AlertChecker] Could not fetch readings for {farm_id}: {exc}")
        return

    online_meta = readings.pop("_online", {"is_online": False, "data_age_minutes": None, "last_seen": None})
    is_online   = online_meta["is_online"]
    age_min     = online_meta.get("data_age_minutes") or 0.0

    # ── Update connectivity state (must happen before early return) ───────
    _track_connectivity(farm_id, is_online)

    # ── Offline alert — only after sustained outage, not brief drops ──────
    # Brief internet blips (< OFFLINE_ALERT_MINUTES) are silently absorbed.
    # During the scheduled hardware-shutdown window the alert is suppressed
    # entirely, and any in-progress offline state is cleared so the "back
    # online" message does not fire when the system restarts next morning.
    key = f"offline_{farm_id}"

    if _in_maintenance_window():
        if key in _active:
            del _active[key]
            _active_farm.pop(key, None)
            _active_type.pop(key, None)
            _alert_gap_start.pop(key, None)
            _last_notified.pop(key, None)
            print(f"[AlertChecker] Maintenance window active — cleared offline state for {farm_id}")
        _force_resolve_farm(farm_id, "maintenance window")
        return  # nothing more to check while hardware is intentionally off

    is_offline_sustained = not is_online and age_min >= config.OFFLINE_ALERT_MINUTES
    active_min_offline   = _since(key)

    _handle(
        key          = key,
        farm_id      = farm_id,
        alert_type   = "offline",
        is_active    = is_offline_sustained,
        sensor_value = age_min,
        threshold    = config.OFFLINE_ALERT_MINUTES,
        alert_msg    = (
            f"🔴 *SENSOR OFFLINE*\n"
            f"Farm: {farm_name}\n"
            f"No new data for *{age_min:.0f} min*\n"
            f"Last seen: {online_meta.get('last_seen', 'unknown')}\n"
            f"Time: {now_str}"
        ),
        reminder_msg = (
            f"🔔 *SENSOR OFFLINE — Still Offline ({active_min_offline:.0f} min)*\n"
            f"Farm: {farm_name}\n"
            f"No new data for *{age_min:.0f} min*\n"
            f"Time: {now_str}"
        ),
        resolved_msg = (
            f"✅ *SENSOR BACK ONLINE*\n"
            f"Farm: {farm_name}\n"
            f"Data resumed after *{active_min_offline:.0f} min* offline\n"
            f"Time: {now_str}"
        ),
    )

    # Skip threshold checks when data is stale — old readings must not trigger alerts
    if not is_online:
        return

    temp = readings.get("temperature", {}).get("value")
    hum  = readings.get("humidity",    {}).get("value")

    # Read thresholds fresh every cycle — picks up any UI changes immediately
    thresholds = settings_service.get()
    temp_warn  = thresholds["temp_warn"]
    hum_warn   = thresholds["hum_warn"]

    # ── Temperature ───────────────────────────────────────────────────────
    key        = f"temperature_{farm_id}"
    is_active  = temp is not None and temp > temp_warn
    active_eff, _ = _effective_duration(key)

    _handle(
        key          = key,
        farm_id      = farm_id,
        alert_type   = "temperature",
        is_active    = is_active,
        sensor_value = temp,
        threshold    = temp_warn,
        alert_msg    = (
            f"🌡️ *TEMPERATURE ALERT*\n"
            f"Farm: {farm_name}\n"
            f"Temperature: *{temp:.1f}°C*  ┃  Threshold: {temp_warn}°C\n"
            f"Time: {now_str}"
        ),
        reminder_msg = (
            f"🔔 *TEMPERATURE — Still Active ({active_eff:.0f} min)*\n"
            f"Farm: {farm_name}\n"
            f"Temperature: *{temp:.1f}°C*  ┃  Threshold: {temp_warn}°C\n"
            f"Time: {now_str}"
        ),
        resolved_msg = (
            f"✅ *TEMPERATURE — Resolved*\n"
            f"Farm: {farm_name}\n"
            f"Temperature is back to normal (active {active_eff:.0f} min)\n"
            f"Time: {now_str}"
        ),
    )

    # ── Humidity ──────────────────────────────────────────────────────────
    key        = f"humidity_{farm_id}"
    is_active  = hum is not None and hum > hum_warn
    active_eff, _ = _effective_duration(key)

    _handle(
        key          = key,
        farm_id      = farm_id,
        alert_type   = "humidity",
        is_active    = is_active,
        sensor_value = hum,
        threshold    = hum_warn,
        alert_msg    = (
            f"💧 *HUMIDITY ALERT*\n"
            f"Farm: {farm_name}\n"
            f"Humidity: *{hum:.1f}%*  ┃  Threshold: {hum_warn}%\n"
            f"Time: {now_str}"
        ),
        reminder_msg = (
            f"🔔 *HUMIDITY — Still Active ({active_eff:.0f} min)*\n"
            f"Farm: {farm_name}\n"
            f"Humidity: *{hum:.1f}%*  ┃  Threshold: {hum_warn}%\n"
            f"Time: {now_str}"
        ),
        resolved_msg = (
            f"✅ *HUMIDITY — Resolved*\n"
            f"Farm: {farm_name}\n"
            f"Humidity is back to normal (active {active_eff:.0f} min)\n"
            f"Time: {now_str}"
        ),
    )

    # ── Hot but not spraying ──────────────────────────────────────────────
    # The checks below only see a pump that runs wrongly. This one sees a pump
    # that does not run at all while it should: a stuck lockout, a setpoint
    # that never landed, a dead relay. See services/spray_watch.py.
    key = f"not_spraying_{farm_id}"
    try:
        watch = spray_watch.check_now(farm_id)
    except Exception as exc:
        print(f"[AlertChecker] Spray watch failed for {farm_id}: {exc}")
        watch = None
    if watch is not None and watch.get("above_c") is not None:
        active_eff, _ = _effective_duration(key)
        above_c  = watch["above_c"]
        now_temp = watch.get("temp_now")
        temp_txt = f"{now_temp:.1f}°C" if now_temp is not None else "unknown"
        # Switched OFF on purpose still alerts (a forgotten OFF is the same
        # silent failure as a forgotten lockout) but says who and how to undo it.
        sw = spray_switch.state(farm_id) if spray_switch.supported(farm_id) else {}
        switched_off = (
            f"⏸ Spraying was switched OFF on the Control page"
            + (f" by {sw['by']}" if sw.get("by") else "")
            + ". 👉 Switch it to Auto there."
        ) if sw.get("mode") == "off" else ""
        _handle(
            key          = key,
            farm_id      = farm_id,
            alert_type   = "not_spraying",
            is_active    = bool(watch.get("active")),
            sensor_value = now_temp,
            threshold    = above_c,
            alert_msg    = (
                f"🚱 *HOT BUT NOT SPRAYING*\n"
                f"Farm: {farm_name}\n"
                f"Temperature has been above *{above_c:.1f}°C* for "
                f"{spray_watch_minutes(farm_id)} min (now *{temp_txt}*) and the pump "
                f"has not run once.\n"
                f"{switched_off or '👉 Check the Control page: setpoint, lockout, relay, power'}\n"
                f"Time: {now_str}"
            ),
            reminder_msg = (
                f"🔔 *HOT BUT NOT SPRAYING — Still ({active_eff:.0f} min)*\n"
                f"Farm: {farm_name}\n"
                f"Now *{temp_txt}*, pump still not running\n"
                + (f"{switched_off}\n" if switched_off else "")
                + f"Time: {now_str}"
            ),
            resolved_msg = (
                f"✅ *SPRAYING / COOLED — Resolved*\n"
                f"Farm: {farm_name}\n"
                f"The pump ran or the greenhouse cooled (after {active_eff:.0f} min)\n"
                f"Time: {now_str}"
            ),
        )

    # ── Spray pump / empty tank ───────────────────────────────────────────
    # Protected farms are checked every minute by run_spray_checks() instead.
    if farm_id not in fast_spray_farms():
        _check_spray(farm_id, measurement, farm_name, now_str, temp, hum)


def _valid(v: float | None) -> bool:
    # Campus logs rows of zeros when its sensor drops out; never compare those.
    return v is not None and v > 0


def _water_verdict(t0: float | None, t1: float | None,
                   h0: float | None, h1: float | None) -> tuple[str, str]:
    """
    ("empty_tank" | "long_spray", the line for the Telegram message) for a
    pump that has run past its limit, from the readings before it started
    (t0, h0) and now (t1, h1).

    Empty tank = no cooling AND no humidity rise. Without a temperature
    comparison it never says empty tank, as before; without humidity it falls
    back to temperature alone.
    """
    if not (_valid(t0) and _valid(t1)):
        return "long_spray", "Temperature comparison unavailable"

    dt = t1 - t0
    cooled = dt <= -config.MIN_TEMP_DROP_AFTER_SPRAY
    temp_txt = f"Temp: {t0:.1f}→{t1:.1f}°C (Δ{dt:+.1f}°C)"

    if _valid(h0) and _valid(h1):
        dh = h1 - h0
        misted = dh >= config.MIN_HUM_RISE_AFTER_SPRAY
        hum_txt = f"Humidity: {h0:.0f}→{h1:.0f}% (Δ{dh:+.1f})"
        if cooled or misted:
            return "long_spray", (f"{temp_txt}\n{hum_txt}\n"
                                  f"Water is coming out — the pump is working hard, not running dry")
        return "empty_tank", (f"🚨 {temp_txt}\n🚨 {hum_txt}\n"
                              f"*No cooling and no humidity rise — tank is likely empty*")

    if cooled:
        return "long_spray", f"Temp dropped {abs(dt):.1f}°C — pump may be slow-draining"
    return "empty_tank", (f"🚨 {temp_txt} — *no cooling* (humidity unavailable)\n"
                          f"*Tank is likely empty*")


def _check_spray(farm_id: str, measurement: str, farm_name: str, now_str: str,
                 temp: float | None, hum: float | None) -> None:
    """
    Is the pump running too long, and is it moving water?

    The pump has run past the farm's limit (config.max_spray_minutes) and is
    still running. It is called an empty tank only when NEITHER sign of water
    showed up since the spray started: the greenhouse did not cool by
    MIN_TEMP_DROP_AFTER_SPRAY, AND its humidity did not rise by
    MIN_HUM_RISE_AFTER_SPRAY. Either one means water is coming out, so the pump
    is working hard rather than running dry, and it is left alone.
    """
    try:
        relay3_df   = db.get_relay3_raw(measurement, time_range="-60m")
        spray_stats = spray_analysis.analyze_spray_events(relay3_df)
    except Exception as exc:
        print(f"[AlertChecker] Spray analysis failed for {farm_id}: {exc}")
        return

    limit = config.max_spray_minutes(farm_id)
    long_event: dict | None = None
    for event in spray_stats.get("spray_events", []):
        if event.get("ongoing") and event["duration_minutes"] > limit:
            long_event = event
            break
    ongoing_duration = long_event["duration_minutes"] if long_event else None

    key        = f"spray_long_{farm_id}"
    is_active  = ongoing_duration is not None
    active_eff, _ = _effective_duration(key)

    # Relay 3 closed right now, at any duration — the question the pump guard
    # has to answer, which is not the same one the alert below asks.
    pump_running = any(e.get("ongoing") for e in spray_stats.get("spray_events", []))

    if is_active:
        dur = ongoing_duration or 0.0
        # The readings just before the pump came on, not some minutes earlier:
        # on a warming afternoon an earlier baseline makes "no cooling" look
        # worse than it is.
        before = db.get_values_at(measurement, ["temperature", "humidity"],
                                  long_event["start_time"]) if long_event else {}
        alert_type, tank_line = _water_verdict(
            before.get("temperature"), temp, before.get("humidity"), hum)

        # A long run while spraying is ON by hand is expected; say so, so the
        # alert reads as "check the tank" rather than "something is broken".
        hand = spray_switch.hand_note(farm_id)
        _handle(
            key          = key,
            farm_id      = farm_id,
            alert_type   = alert_type,
            is_active    = True,
            sensor_value = dur,
            threshold    = limit,
            alert_msg    = (
                f"⚠️ *ABNORMAL SPRAY — ALERT*\n"
                f"Farm: {farm_name}\n"
                f"Pump running: *{dur:.1f} min*  ┃  Max: {limit:g} min\n"
                f"{tank_line}\n"
                + (f"{hand}\n" if hand else "")
                + f"👉 Check water tank and relay\n"
                f"Time: {now_str}"
            ),
            reminder_msg = (
                f"🔔 *ABNORMAL SPRAY — Still Active ({active_eff:.0f} min)*\n"
                f"Farm: {farm_name}\n"
                f"Pump still running: *{dur:.1f} min*\n"
                f"{tank_line}\n"
                f"👉 Pump has not stopped — check immediately\n"
                f"Time: {now_str}"
            ),
            resolved_msg = (
                f"✅ *SPRAY PUMP — Stopped*\n"
                f"Farm: {farm_name}\n"
                f"Pump stopped after *{active_eff:.0f} min* of abnormal running\n"
                f"👉 Check tank water level before next spray cycle\n"
                f"Time: {now_str}"
            ),
        )

        # Act, rather than only tell someone. alert_type is "empty_tank" only
        # when the pump has run long AND the temperature has not fallen, which
        # together mean it is moving no water — the condition that destroys a
        # pump. Everything the guard needs is already known here, including the
        # effective duration with offline gaps excluded, so this is the one
        # place that can make the decision honestly.
        #
        # Deliberately after _handle: the human is told first, and the guard's
        # own message then says what was done about it.
        try:
            pump_guard.consider(farm_id, alert_type, active_eff, temp, ran_minutes=dur)
        except Exception as exc:
            # A failure here must never stop the remaining farms being checked.
            print(f"[AlertChecker] Pump guard failed for {farm_id}: {exc}")

        # After the guard, so the owner's message can say if the pump is locked.
        _ask_owner_to_check_tank(key, farm_id, alert_type)
    else:
        _owner_told.discard(key)
        _handle(
            key=key, farm_id=farm_id, alert_type="long_spray",
            is_active=False, sensor_value=None, threshold=limit,
            alert_msg="", reminder_msg="",
            resolved_msg=(
                f"✅ *SPRAY PUMP — Stopped*\n"
                f"Farm: {farm_name}\n"
                f"Pump stopped after *{active_eff:.0f} min* of abnormal running\n"
                f"👉 Check tank water level before next spray cycle\n"
                f"Time: {now_str}"
            ),
        )

    # Did the lockout actually stop the pump? Checked on every cycle with the
    # real relay state, not from inside either branch above: `is_active` only
    # flags events past the farm's limit, so a pump that stopped and
    # re-engaged two minutes ago would take the inactive branch and have its
    # lockout recorded as confirmed while the relay is closed. pump_guard
    # ignores this until its own verification window has passed.
    try:
        pump_guard.verify(farm_id, pump_running=pump_running)
    except Exception as exc:
        print(f"[AlertChecker] Pump guard verify failed for {farm_id}: {exc}")

    # Then the one automatic release, and the forgiving of an old strike. Also
    # every cycle, because both are about the farm having cooled or stayed
    # quiet over time, neither of which is tied to an alert firing.
    try:
        pump_guard.maybe_auto_release(farm_id, temp)
    except Exception as exc:
        print(f"[AlertChecker] Pump guard auto-release failed for {farm_id}: {exc}")


def spray_watch_minutes(farm_id: str) -> int:
    return int((config.SPRAY_WATCH.get(farm_id) or {}).get("minutes", 30))


# ── Entry point ───────────────────────────────────────────────────────────

# The 5-minute check and the 1-minute spray check share the alert state above
# and pump_guard.json; never let them run at the same time.
_lock = threading.Lock()


def fast_spray_farms() -> list[str]:
    """Farms whose spray check runs every SPRAY_CHECK_INTERVAL_MINUTES: the protected ones."""
    return [f for f, cfg in config.DRY_RUN_PROTECTION.items()
            if cfg.get("enabled") and f in config.FARMS]


def run_spray_checks() -> None:
    """
    The spray check alone, for protected farms, every minute. A dry pump is
    damaged by every minute it runs, so it should not wait for the 5-minute
    check. Same rules as _check_farm: nothing during the maintenance window or
    while the farm's data is stale.
    """
    if _in_maintenance_window():
        return
    with _lock:
        for farm_id in fast_spray_farms():
            try:
                farm = config.FARMS[farm_id]
                readings = db.get_latest_readings(farm["measurement"], config.FARM_FIELDS[farm_id])
                if not readings.pop("_online", {}).get("is_online"):
                    continue
                _check_spray(
                    farm_id, farm["measurement"], farm["display_name"],
                    datetime.now(config.TIMEZONE).strftime("%Y-%m-%d %H:%M:%S"),
                    readings.get("temperature", {}).get("value"),
                    readings.get("humidity", {}).get("value"),
                )
            except Exception as exc:
                print(f"[AlertChecker] Spray check failed for {farm_id}: {exc}")


def run_all_checks() -> None:
    """Check every configured farm. Called by the background scheduler."""
    with _lock:
        _run_all_checks()


def _run_all_checks() -> None:
    print(f"[AlertChecker] Running at {datetime.now(config.TIMEZONE).strftime('%H:%M:%S')}")
    for farm_id in config.FARMS:
        try:
            _check_farm(farm_id)
        except Exception as exc:
            print(f"[AlertChecker] Unhandled error for {farm_id}: {exc}")
        # Outside _check_farm on purpose: that returns early during the
        # maintenance window and when the farm is offline, and a locked-out
        # pump is worth a morning reminder in both cases.
        try:
            pump_guard.remind_if_due(farm_id)
        except Exception as exc:
            print(f"[AlertChecker] Lockout reminder failed for {farm_id}: {exc}")
