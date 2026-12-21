"""
Weekly summary — the last seven days of one farm, in the few numbers that
decide whether anyone needs to act.

The Analytics page answers "how did the climate behave, statistically". This
answers the questions actually asked on a Monday morning:

  1. Is anything wrong that needs a person?   (attention list, worst first)
  2. Did the pump spray, and when it was hot?  (sprays, hot days without one)
  3. How hot did it get?                       (real peak, not a window average)
  4. Did the system report all week?           (data hours, missing days)
  5. What did the alerts say?                  (critical vs warning, new only)

Each figure comes with last week's value, so "is this worse" needs no memory.
A day-by-day list backs the totals, one row per day.

Sources, chosen so this stays cheap:
  - sprays from spray_log_service's stored events (synced every 5 min), not
    a fresh relay scan;
  - one raw temperature/humidity pull for 14 days, for real peaks and the
    hours actually covered;
  - alert counts from the alert log.
"""
from __future__ import annotations

import time as _time
from datetime import date, datetime, timedelta, timezone

import pandas as pd

import config
from services import alert_log_service as alert_log
from services import influxdb_service as db
from services import pump_guard, spray_analysis, spray_log_service, spray_watch
from services.daily_digest import _bounds, _coverage

DAYS = 7
SHORT_DAY_MIN = 4 * 60      # under 4 h of data counts as a short day, as in the digest
_CACHE_TTL_S = 300
_cache: dict[tuple[str, date], tuple[float, dict]] = {}


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _day_rows(farm_id: str, first: date, last: date) -> list[dict]:
    """One dict per local day in [first, last], oldest first."""
    farm = config.FARMS[farm_id]
    readings = db.get_raw_fields(
        farm["measurement"], ["temperature", "humidity"],
        start_date=first.isoformat(), end_date=last.isoformat(),
    )
    if not readings.empty:
        readings = readings.copy()
        readings["day"] = readings["time"].dt.tz_convert(config.TZ_NAME).dt.date

    s, _ = _bounds(first)
    _, e = _bounds(last)
    events = spray_log_service.events_between(farm_id, _utc_iso(s), _utc_iso(e))

    above_c, _src = spray_watch.threshold(farm_id)
    rows: list[dict] = []
    day = first
    while day <= last:
        row: dict = {"date": day.isoformat()}
        if not readings.empty:
            today = readings[readings["day"] == day]
            temps = today[today["field"] == "temperature"]
            hums = today[today["field"] == "humidity"]
        else:
            temps = hums = readings

        if not temps.empty:
            peak = temps.loc[temps["value"].idxmax()]
            row["peak_temp"] = round(float(peak["value"]), 1)
            row["peak_at"] = peak["time"].astimezone(config.TIMEZONE).strftime("%H:%M")
            cov = _coverage(temps["time"])
            if cov:
                f, l, covered = cov
                row["data_from"] = f.astimezone(config.TIMEZONE).strftime("%H:%M")
                row["data_to"] = l.astimezone(config.TIMEZONE).strftime("%H:%M")
                row["data_minutes"] = round(covered)
            else:
                row["data_minutes"] = 0
        else:
            row["data_minutes"] = 0
        if not hums.empty:
            row["hum_min"] = round(float(hums["value"].min()))
            row["hum_max"] = round(float(hums["value"].max()))

        ds, de = _bounds(day)
        todays = [ev for ev in events
                  if _utc_iso(ds) <= ev["start_time"] < _utc_iso(de)]
        row["sprays"] = len(todays)
        row["spray_minutes"] = round(sum(ev["duration_min"] or 0 for ev in todays), 1)

        # "Hot" uses the same line as the hot-but-not-spraying alarm, so the
        # summary and the alarm never disagree about what a hot day is. A farm
        # without a watch line (campus) has no hot days to report.
        row["hot"] = bool(above_c is not None and row.get("peak_temp", 0) > above_c)
        row["hot_no_spray"] = row["hot"] and row["sprays"] == 0

        counts = alert_log.count_alerts(farm_id, _utc_iso(ds), _utc_iso(de))
        row["critical_alerts"] = sum(n for t, n in counts.items() if t in alert_log.CRITICAL_TYPES)
        row["warning_alerts"] = sum(n for t, n in counts.items() if t not in alert_log.CRITICAL_TYPES)
        row["alerts_by_type"] = counts
        rows.append(row)
        day += timedelta(days=1)
    return rows


def _totals(rows: list[dict], fogger_spec: dict | None) -> dict:
    with_data = [r for r in rows if r["data_minutes"] > 0]
    peak_row = max(with_data, key=lambda r: r.get("peak_temp", -999), default=None)
    spray_min = sum(r["spray_minutes"] for r in rows)
    by_type: dict[str, int] = {}
    for r in rows:
        for t, n in r["alerts_by_type"].items():
            by_type[t] = by_type.get(t, 0) + n
    return {
        "sprays":             sum(r["sprays"] for r in rows),
        "spray_minutes":      round(spray_min, 1),
        "spray_days":         sum(1 for r in rows if r["sprays"]),
        "water_liters":       spray_analysis.estimate_water_liters(spray_min, fogger_spec),
        "hot_days":           sum(1 for r in rows if r["hot"]),
        "hot_days_no_spray":  sum(1 for r in rows if r["hot_no_spray"]),
        "peak_temp":          peak_row.get("peak_temp") if peak_row else None,
        "peak_date":          peak_row["date"] if peak_row else None,
        "peak_at":            peak_row.get("peak_at") if peak_row else None,
        "days_with_data":     len(with_data),
        "data_hours_avg":     round(sum(r["data_minutes"] for r in with_data) / 60 / len(with_data), 1)
                              if with_data else 0,
        "short_days":         sum(1 for r in with_data if r["data_minutes"] < SHORT_DAY_MIN),
        "critical_alerts":    sum(r["critical_alerts"] for r in rows),
        "warning_alerts":     sum(r["warning_alerts"] for r in rows),
        "alerts_by_type":     by_type,
    }


def _weekday(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%a")


def _attention(farm_id: str, rows: list[dict], t: dict, above_c: float | None) -> list[dict]:
    """What needs a person, worst first. Empty means a normal week."""
    out: list[dict] = []
    now = datetime.now(config.TIMEZONE)

    lock = pump_guard.state(farm_id)
    if lock:
        at = datetime.fromisoformat(lock["locked_at"]).astimezone(config.TIMEZONE)
        n = (now.date() - at.date()).days
        out.append({"level": "critical", "text":
            f"The pump is locked out since {at:%a %d %b} ({n} day{'s' if n != 1 else ''}). "
            "It cannot spray until you refill the tank and release it on the Control page."})
    elif t["hot_days_no_spray"]:
        days = ", ".join(_weekday(r["date"]) for r in rows if r["hot_no_spray"])
        out.append({"level": "critical" if t["hot_days_no_spray"] >= 2 else "warning", "text":
            f"Hot on {t['hot_days_no_spray']} day{'s' if t['hot_days_no_spray'] != 1 else ''} "
            f"({days}) above {above_c:.1f} °C, but the pump did not spray. "
            "Check the setpoint, the relay and the pump's power."})

    pump_crit = {k: v for k, v in t["alerts_by_type"].items()
                 if k in ("empty_tank", "pump_guard_failed")}
    if pump_crit:
        parts = [f"{v} {'empty tank' if k == 'empty_tank' else 'pump stop FAILED'}"
                 for k, v in pump_crit.items()]
        out.append({"level": "critical", "text":
            f"Pump trouble: {', '.join(parts)} alert{'s' if sum(pump_crit.values()) != 1 else ''}. "
            "See the Alert Log."})

    # Today is still running: three hours of data by 11:00 is not a short day.
    today = now.date().isoformat()
    done = [r for r in rows if r["date"] != today]
    missing = [r for r in done if r["data_minutes"] == 0]
    short = [r for r in done if 0 < r["data_minutes"] < SHORT_DAY_MIN]
    if missing and not any(r["data_minutes"] for r in rows):
        out.append({"level": "warning", "text":
            "No data all week. Check power and internet at the farm."})
    elif missing:
        out.append({"level": "warning", "text":
            f"No data on {len(missing)} day{'s' if len(missing) != 1 else ''} "
            f"({', '.join(_weekday(r['date']) for r in missing)}). Check power and internet at the farm."})
    if short:
        out.append({"level": "warning", "text":
            f"Data for under 4 hours on {len(short)} day{'s' if len(short) != 1 else ''} "
            f"({', '.join(_weekday(r['date']) for r in short)})."})
    return out


def build(farm_id: str, end_day: date | None = None) -> dict:
    """Summary of the 7 days ending on end_day (default today, so far), plus the 7 before."""
    end_day = end_day or datetime.now(config.TIMEZONE).date()
    hit = _cache.get((farm_id, end_day))
    if hit and _time.monotonic() - hit[0] < _CACHE_TTL_S:
        return hit[1]

    start = end_day - timedelta(days=DAYS - 1)
    prev_start = start - timedelta(days=DAYS)
    rows = _day_rows(farm_id, prev_start, end_day)
    prev_rows, rows = rows[:DAYS], rows[DAYS:]

    fogger = config.FARMS[farm_id].get("fogger_spec")
    totals = _totals(rows, fogger)
    above_c, source = spray_watch.threshold(farm_id)
    last = spray_log_service.latest_event(farm_id)

    result = {
        "farm":        farm_id,
        "start":       start.isoformat(),
        "end":         end_day.isoformat(),
        "today":       datetime.now(config.TIMEZONE).date().isoformat(),
        "hot_above_c": above_c,
        "hot_source":  source,
        "last_spray":  last["end_time"] if last else None,
        "attention":   _attention(farm_id, rows, totals, above_c),
        "this_week":   totals,
        "last_week":   _totals(prev_rows, fogger),
        "days":        [{k: v for k, v in r.items() if k != "alerts_by_type"} for r in reversed(rows)],
        "generated_at": datetime.now(config.TIMEZONE).isoformat(),
    }
    _cache[(farm_id, end_day)] = (_time.monotonic(), result)
    return result
