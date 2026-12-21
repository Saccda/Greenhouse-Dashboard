"""
Daily summary — one Telegram message each morning about yesterday.

The point is that nobody has to open the dashboard to know the farms are all
right. Read in ten seconds, it answers: did it spray, how hot did it get, was
the system online, what went wrong, and is the pump free to spray today.

One message per farm, to that farm's team chat. Farm owners do not get this;
they get the weekly Khmer message (services/farmer_weekly.py).

Formatting is Telegram's legacy Markdown, where _ and * are markup, so no
free text with underscores goes in (alert types are mapped to labels).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

import pandas as pd

import config
from services import alert_log_service as alert_log
from services import influxdb_service as db
from services import pump_guard, spray_analysis, spray_log_service, telegram_service

_LABEL = {
    "temperature":       "temperature",
    "humidity":          "humidity",
    "offline":           "offline",
    "not_spraying":      "hot but not spraying",
    "empty_tank":        "empty tank",
    "long_spray":        "long spray",
    "pump_lockout":      "pump lockout",
    "pump_guard_failed": "pump stop FAILED",
}


def yesterday() -> date:
    return (datetime.now(config.TIMEZONE) - timedelta(days=1)).date()


def header(day: date) -> str:
    return f"\U0001F4CB *Daily summary — {day:%a %d %b}*"


def _bounds(day: date) -> tuple[datetime, datetime]:
    start = config.TIMEZONE.localize(datetime.combine(day, time.min))
    return start, start + timedelta(days=1)


def _coverage(times: pd.Series) -> tuple[datetime, datetime, float] | None:
    """
    (first sample, last sample, minutes actually covered) for one day.

    Reported as real hours rather than a percentage of the maintenance window:
    Kampot's data starts around 08:45, not at the configured 06:00, so a
    percentage would read as an outage on every normal day.
    Gaps over 4x the usual spacing are not counted as covered.
    """
    t = times.sort_values()
    if len(t) < 2:
        return None
    gaps = t.diff().dropna()
    limit = max(gaps.median() * 4, pd.Timedelta(minutes=2))
    covered = gaps[gaps <= limit].sum().total_seconds() / 60
    return t.iloc[0], t.iloc[-1], covered


def _ago(when: datetime, now: datetime) -> str:
    days = (now.date() - when.astimezone(config.TIMEZONE).date()).days
    return "today" if days == 0 else "yesterday" if days == 1 else f"{days} days ago"


def farm_section(farm_id: str, day: date) -> str:
    """One farm's block of the summary, or "" if it had no data and nothing to report."""
    farm = config.FARMS[farm_id]
    name = farm["display_name"]
    m    = farm["measurement"]
    field = config.FARM_SPRAY_FIELD.get(farm_id, "relay3")
    d = day.isoformat()
    now = datetime.now(config.TIMEZONE)
    lock = pump_guard.state(farm_id)

    readings = db.get_raw_fields(m, ["temperature", "humidity"], start_date=d, end_date=d)
    temps = readings[readings["field"] == "temperature"] if not readings.empty else readings
    hums  = readings[readings["field"] == "humidity"]    if not readings.empty else readings

    if temps.empty and not lock:
        return ""

    lines = [f"*{name}*"]

    # Spraying
    stats = spray_analysis.analyze_spray_events(
        db.get_relay3_raw(m, field, start_date=d, end_date=d), field)
    if stats["total_sprays"]:
        water = spray_analysis.estimate_water_liters(stats["total_spray_minutes"], farm.get("fogger_spec"))
        lines.append(
            f"\U0001F4A7 Sprayed {stats['total_sprays']}× · "
            f"{spray_analysis.format_duration(stats['total_spray_minutes'])}"
            + (f" · ~{water:,.0f} L" if water else "")
        )
    else:
        last = spray_log_service.latest_event(farm_id)
        st = spray_log_service.summary(farm_id)
        if last:
            when = datetime.fromisoformat(last["end_time"].replace("Z", "+00:00"))
            tail = f"last spray {when.astimezone(config.TIMEZONE):%d %b} ({_ago(when, now)})"
        elif st.get("record_since"):
            since = datetime.fromisoformat(st["record_since"].replace("Z", "+00:00"))
            tail = f"no spray on record since {since.astimezone(config.TIMEZONE):%d %b}"
        else:
            tail = "no spray on record"
        warn = " ⚠️" if st.get("status") in ("alarm", "locked") else ""
        lines.append(f"\U0001F4A7 Did not spray —{warn} {tail}")

    # Conditions
    if not temps.empty:
        peak = temps.loc[temps["value"].idxmax()]
        cond = f"\U0001F321 Peak {peak['value']:.1f} °C at {peak['time'].astimezone(config.TIMEZONE):%H:%M}"
        if not hums.empty:
            cond += f" · humidity {hums['value'].min():.0f}–{hums['value'].max():.0f} %"
        lines.append(cond)
        cov = _coverage(temps["time"])
        if cov:
            first, last, covered = cov
            span = (last - first).total_seconds() / 60
            gap_note = f", {span - covered:.0f} min of gaps" if span - covered >= 15 else ""
            lines.append(
                f"\U0001F4F6 Data {first:%H:%M}–{last:%H:%M} "
                f"({spray_analysis.format_duration(covered)}{gap_note})"
                + (" ⚠️ short day" if covered < 4 * 60 else "")
            )
    else:
        lines.append("\U0001F4F6 No data received")

    # Alerts
    s, e = _bounds(day)
    counts = alert_log.count_alerts(
        farm_id,
        s.astimezone(timezone.utc).isoformat(),
        e.astimezone(timezone.utc).isoformat(),
    )
    if counts:
        crit = [t for t in counts if t in alert_log.CRITICAL_TYPES]
        order = crit + [t for t in counts if t not in crit]
        lines.append("\U0001F514 Alerts: " + ", ".join(
            f"{counts[t]} {_LABEL.get(t, t.replace('_', ' '))}" for t in order))
    else:
        lines.append("\U0001F514 No alerts")

    # Pump
    if lock:
        locked_at = datetime.fromisoformat(lock["locked_at"]).astimezone(config.TIMEZONE)
        days = (now.date() - locked_at.date()).days
        lines.append(
            f"\U0001F512 *Pump LOCKED* since {locked_at:%d %b} ({days} day{'s' if days != 1 else ''}) "
            f"— refill the tank and release it on the Control page"
        )
    else:
        st = spray_log_service.summary(farm_id)
        if st.get("status") == "alarm":
            lines.append(
                f"⚠️ *Pump has not sprayed* on {st['hot_days_since']} hot days "
                f"(above {st['watch_above_c']:.1f} °C) — check setpoint, relay and power"
            )
        else:
            lines.append("✅ Pump free to spray")

    return "\n".join(lines)


def build(day: date | None = None) -> dict[str, str]:
    """{farm_id: that farm's whole message}. One message per farm, never combined."""
    day = day or yesterday()
    messages: dict[str, str] = {}
    for farm_id in config.FARMS:
        name = config.FARMS[farm_id]["display_name"]
        try:
            sec = farm_section(farm_id, day)
        except Exception as exc:
            print(f"[Digest] {farm_id}: failed: {exc}")
            sec = f"*{name}*\nSummary unavailable ({type(exc).__name__})"
        # A farm that sent nothing still gets its line, so silence is never
        # mistaken for "all fine".
        body = sec or f"*{name}*\nNo data yesterday."
        messages[farm_id] = f"{header(day)}\n\n{body}"
    return messages


def send_daily_digest() -> None:
    """
    Scheduler entry point. Each farm is its own message, sent to that farm's
    team chat (config.FARM_TEAM_CHAT_IDS, else the shared one), so one farm's
    summary is never read as another's.

    Team only. Farm owners get the weekly Khmer message (farmer_weekly) instead;
    this one is full of things the team handles (data gaps, alert counts).
    """
    day = yesterday()
    messages = build(day)
    for farm_id, text in messages.items():
        telegram_service.send_farm(farm_id, text)
    print(f"[Digest] Sent summary for {day} ({len(messages)} farm message(s))")
