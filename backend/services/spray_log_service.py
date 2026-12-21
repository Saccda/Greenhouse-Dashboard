"""
Spray log — a permanent record of every spray, and the answer to
"when did this farm last spray?"

WHY THIS EXISTS
    Spray events used to be worked out from InfluxDB on every request, and the
    dashboard asked only about the last 24 hours. So it could say "did not run
    today", but never "last ran 34 days ago". And InfluxDB Cloud keeps 30 days,
    so after a month even a manual query cannot find the last spray: the
    evidence has been deleted.

    This copies each finished spray into SQLite (the same alerts.db the alert
    log uses), where it never expires. The very first sync backfills the 30
    days InfluxDB still holds.

HOW
    sync_all() runs every few minutes on the scheduler. For each farm it reads
    the pump relay from a little before the last sync up to now, runs the same
    event detection the dashboard uses, and upserts finished events. The
    overlap means an event that was still running at the last sync is caught
    once it ends. It reads InfluxDB and writes only local SQLite, so it sends
    nothing and controls nothing.

    It also records how many days since the last spray the greenhouse got hot
    enough that the pump should have run (see spray_watch.threshold). That is
    what turns "34 days" from a number into a problem on the dashboard: a
    month without spraying in the cool season is fine; a month of 37 °C
    afternoons is not.
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Generator

import config
from services import influxdb_service as db
from services import pump_guard, spray_analysis, spray_watch

_DB_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "alerts.db")

#: Re-read this far back before the last sync, so a spray that was still
#: running last time is recorded once it has ended.
_OVERLAP = timedelta(hours=3)

#: InfluxDB Cloud's retention. Asking for more returns nothing extra.
_RETENTION = timedelta(days=30)


@contextmanager
def _conn() -> Generator[sqlite3.Connection, None, None]:
    con = sqlite3.connect(_DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db() -> None:
    os.makedirs(os.path.dirname(_DB_PATH), exist_ok=True)
    with _conn() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS spray_events (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                farm_id      TEXT    NOT NULL,
                start_time   TEXT    NOT NULL,   -- UTC, ...Z
                end_time     TEXT    NOT NULL,   -- UTC, ...Z
                duration_min REAL    NOT NULL,
                incomplete   INTEGER NOT NULL DEFAULT 0,  -- cut short by a feed gap
                recorded_at  TEXT    NOT NULL,
                UNIQUE (farm_id, start_time)
            )
        """)
        con.execute("""
            CREATE INDEX IF NOT EXISTS idx_spray_farm_end
            ON spray_events(farm_id, end_time DESC)
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS spray_sync (
                farm_id         TEXT PRIMARY KEY,
                record_since    TEXT,     -- oldest sample ever synced: "no spray since X" starts here
                synced_until    TEXT,     -- newest sample seen
                spraying_now    INTEGER NOT NULL DEFAULT 0,
                ongoing_start   TEXT,
                watch_above_c   REAL,
                watch_source    TEXT,
                hot_days_since  INTEGER,  -- days above watch_above_c since the last spray
                hottest_since   REAL,
                checked_at      TEXT
            )
        """)


def _utc(value: Any) -> str:
    """Any aware datetime / ISO string → 'YYYY-MM-DDTHH:MM:SSZ'."""
    dt = datetime.fromisoformat(str(value)) if not isinstance(value, datetime) else value
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _state(farm_id: str) -> dict[str, Any] | None:
    with _conn() as con:
        row = con.execute("SELECT * FROM spray_sync WHERE farm_id = ?", (farm_id,)).fetchone()
    return dict(row) if row else None


def latest_event(farm_id: str) -> dict[str, Any] | None:
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM spray_events WHERE farm_id = ? ORDER BY end_time DESC LIMIT 1",
            (farm_id,),
        ).fetchone()
    return dict(row) if row else None


def events_between(farm_id: str, start_utc: str, end_utc: str) -> list[dict[str, Any]]:
    """Finished sprays that started in [start, end). Bounds are UTC '...Z' strings, like the rows."""
    with _conn() as con:
        rows = con.execute(
            "SELECT * FROM spray_events WHERE farm_id = ? AND start_time >= ? AND start_time < ? "
            "ORDER BY start_time",
            (farm_id, start_utc, end_utc),
        ).fetchall()
    return [dict(r) for r in rows]


# ── Sync ────────────────────────────────────────────────────────────────────

def sync_farm(farm_id: str) -> dict[str, Any]:
    farm = config.FARMS[farm_id]
    field = config.FARM_SPRAY_FIELD.get(farm_id, "relay3")
    now = datetime.now(timezone.utc)
    floor = now - _RETENTION

    st = _state(farm_id)
    last_sync = _parse(st["synced_until"]) if st else None
    start = max(last_sync - _OVERLAP, floor) if last_sync else floor

    df = db.get_relay3_raw(farm["measurement"], field, time_range=_utc(start))
    pump = df[df["field"] == field].sort_values("time") if not df.empty else df
    stats = spray_analysis.analyze_spray_events(df, field)

    first_on = (not pump.empty) and float(pump.iloc[0]["value"]) >= 1
    first_t = pump.iloc[0]["time"].isoformat() if not pump.empty else None

    spraying_now, ongoing_start, written = False, None, 0
    recorded_at = _utc(now)
    with _conn() as con:
        for e in stats.get("spray_events", []):
            if e.get("ongoing"):
                spraying_now, ongoing_start = True, _utc(e["start_time"])
                continue
            # The window opened mid-spray, so this event's start is our window
            # edge, not the pump's. Its real start was recorded last time.
            if st and first_on and e["start_time"] == first_t:
                continue
            con.execute(
                """
                INSERT INTO spray_events
                    (farm_id, start_time, end_time, duration_min, incomplete, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (farm_id, start_time) DO UPDATE SET
                    end_time = excluded.end_time,
                    duration_min = excluded.duration_min,
                    incomplete = excluded.incomplete
                """,
                (farm_id, _utc(e["start_time"]), _utc(e["end_time"]),
                 float(e["duration_minutes"]), int(bool(e.get("incomplete"))), recorded_at),
            )
            written += 1

    synced_until = _utc(pump["time"].max()) if not pump.empty else (st or {}).get("synced_until")
    record_since = (st or {}).get("record_since") or (_utc(pump["time"].min()) if not pump.empty else None)

    hot = _hot_since_last_spray(farm_id, record_since, spraying_now)

    with _conn() as con:
        con.execute(
            """
            INSERT INTO spray_sync
                (farm_id, record_since, synced_until, spraying_now, ongoing_start,
                 watch_above_c, watch_source, hot_days_since, hottest_since, checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (farm_id) DO UPDATE SET
                record_since = excluded.record_since,
                synced_until = excluded.synced_until,
                spraying_now = excluded.spraying_now,
                ongoing_start = excluded.ongoing_start,
                watch_above_c = excluded.watch_above_c,
                watch_source = excluded.watch_source,
                hot_days_since = excluded.hot_days_since,
                hottest_since = excluded.hottest_since,
                checked_at = excluded.checked_at
            """,
            (farm_id, record_since, synced_until, int(spraying_now), ongoing_start,
             hot["above_c"], hot["source"], hot["days"], hot["hottest"], recorded_at),
        )
    return {"farm": farm_id, "events_written": written, "spraying_now": spraying_now, **hot}


def _hot_since_last_spray(farm_id: str, record_since: str | None, spraying_now: bool) -> dict[str, Any]:
    """
    On how many separate days, since the pump last stopped, did the greenhouse
    pass the line above which it should have been spraying.
    """
    above_c, source = spray_watch.threshold(farm_id)
    out = {"above_c": above_c, "source": source, "days": None, "hottest": None}
    if above_c is None:
        return out
    if spraying_now:
        out["days"] = 0
        return out

    last = latest_event(farm_id)
    ref = _parse(last["end_time"]) if last else _parse(record_since)
    if ref is None:
        return out
    ref = max(ref, datetime.now(timezone.utc) - _RETENTION)

    hourly = db.get_field_max_by_hour(config.FARMS[farm_id]["measurement"], "temperature", _utc(ref))
    if hourly.empty:
        out["days"] = 0
        return out
    hot = hourly[hourly["value"] > above_c]
    out["days"] = int(hot["time"].dt.tz_convert(config.TZ_NAME).dt.date.nunique()) if not hot.empty else 0
    out["hottest"] = round(float(hourly["value"].max()), 1)
    return out


def sync_all() -> None:
    """Scheduler entry point. One farm failing must not stop the others."""
    for farm_id in config.FARMS:
        try:
            r = sync_farm(farm_id)
            print(f"[SprayLog] {farm_id}: +{r['events_written']} events, "
                  f"spraying_now={r['spraying_now']}, hot_days_since={r['days']}")
        except Exception as exc:
            print(f"[SprayLog] {farm_id}: sync failed: {exc}")


# ── Reading ─────────────────────────────────────────────────────────────────

def summary(farm_id: str) -> dict[str, Any]:
    """
    Everything the dashboard needs to answer "when did it last spray, and is
    that a problem". Reads SQLite and the lockout file only; no InfluxDB.

    status:
      locked    the pump guard is holding the pump off
      alarm     hot on 2+ days since the last spray: the pump should have run
      watch     hot on 1 day since the last spray
      ok        sprayed since it was last hot, or spraying now
      unknown   not synced yet, or this farm has no watch line
    """
    st = _state(farm_id) or {}
    last = latest_event(farm_id)
    lock = pump_guard.state(farm_id)
    hot_days = st.get("hot_days_since")

    if lock:
        status = "locked"
    elif st.get("spraying_now"):
        status = "ok"
    elif not st or hot_days is None:
        status = "unknown"
    elif hot_days >= 2:
        status = "alarm"
    elif hot_days == 1:
        status = "watch"
    else:
        status = "ok"

    return {
        "farm":           farm_id,
        "status":         status,
        "last_spray":     None if not last else {
            "start_time":       last["start_time"],
            "end_time":         last["end_time"],
            "duration_minutes": last["duration_min"],
            "incomplete":       bool(last["incomplete"]),
        },
        "spraying_now":   bool(st.get("spraying_now")),
        "ongoing_start":  st.get("ongoing_start"),
        "record_since":   st.get("record_since"),
        "synced_until":   st.get("synced_until"),
        "checked_at":     st.get("checked_at"),
        "watch_above_c":  st.get("watch_above_c"),
        "watch_source":   st.get("watch_source"),
        "hot_days_since": hot_days,
        "hottest_since":  st.get("hottest_since"),
        "locked_since":   (lock or {}).get("locked_at"),
    }
