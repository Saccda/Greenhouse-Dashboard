"""
InfluxDB service — connection-per-request pattern.

Each public function opens a fresh InfluxDBClient, runs its query,
closes the client, and returns plain Python dicts/lists.  This completely
eliminates the long-running connection timeout that plagued the original
global-client design.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from typing import Generator

import pandas as pd
from influxdb_client import InfluxDBClient
from influxdb_client.client.write_api import SYNCHRONOUS

import config


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

@contextmanager
def _client() -> Generator[any, None, None]:
    """Context manager that creates and cleanly closes a fresh InfluxDB client."""
    c = InfluxDBClient(
        url=config.INFLUXDB_URL,
        token=config.INFLUXDB_TOKEN,
        org=config.INFLUXDB_ORG,
        timeout=30_000,       # 30 s request timeout
        enable_gzip=True,
    )
    try:
        yield c.query_api()
    finally:
        c.close()


def _run_query(flux: str) -> pd.DataFrame:
    """Execute a Flux query and return a tidy DataFrame."""
    with _client() as api:
        tables = api.query(flux)

    rows: list[dict] = []
    for table in tables:
        for record in table.records:
            rows.append({
                "time":  record["_time"],
                "field": record["_field"],
                "value": record["_value"],
            })

    if not rows:
        return pd.DataFrame(columns=["time", "field", "value"])

    df = pd.DataFrame(rows)
    df["time"] = pd.to_datetime(df["time"]).dt.tz_convert(config.TIMEZONE)
    return df


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def health_check() -> bool:
    """Return True if InfluxDB is reachable."""
    try:
        bucket = config.INFLUXDB_BUCKET
        flux = f'from(bucket: "{bucket}") |> range(start: -1m) |> limit(n: 1)'
        with _client() as api:
            api.query(flux)
        return True
    except Exception:
        return False


def _field_filter(fields: list[str]) -> str:
    """Build a Flux `r._field == "x" or r._field == "y" or ...` clause."""
    return " or\n       ".join(f'r._field == "{f}"' for f in fields)


def get_latest_readings(measurement: str, fields: list[str]) -> dict:
    """
    Return the most recent value for each field in the measurement.

    `fields` is the farm's own field list (config.FARM_FIELDS[farm]) — Kampot/
    Kep query temperature/humidity/relay1-3, campus queries temperature/
    humidity/CH1-8, etc.

    Returns a dict:
      {
        "_online": {"is_online": bool, "data_age_minutes": float, "last_seen": str|None},
        "temperature": {"value": 32.1, "timestamp": "..."},
        ...
      }

    "_online" must be popped by the caller before iterating over field readings.
    is_online = False when the newest reading is older than DATA_STALE_MINUTES.
    """
    bucket = config.INFLUXDB_BUCKET
    flux = f'''
from(bucket: "{bucket}")
  |> range(start: -6h)
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => {_field_filter(fields)})
  |> last()
'''
    try:
        df = _run_query(flux)
    except Exception as e:
        print(f"[InfluxDB] get_latest_readings failed: {e}")
        return {"_online": {"is_online": False, "data_age_minutes": None, "last_seen": None}}

    if df.empty:
        return {"_online": {"is_online": False, "data_age_minutes": None, "last_seen": None}}

    # Compute data age from the most recent timestamp
    most_recent  = df["time"].max()
    now          = datetime.now(config.TIMEZONE)
    age_minutes  = (now - most_recent).total_seconds() / 60
    is_online    = age_minutes <= config.DATA_STALE_MINUTES

    result: dict = {
        "_online": {
            "is_online":        is_online,
            "data_age_minutes": round(age_minutes, 1),
            "last_seen":        most_recent.isoformat(),
        }
    }
    for _, row in df.iterrows():
        field = row["field"]
        result[field] = {
            "value":     row["value"],
            "timestamp": row["time"].isoformat(),
        }
    return result


def _tz_offset() -> str:
    """Return the configured timezone offset as '+HH:MM' string."""
    now = datetime.now(config.TIMEZONE)
    total_seconds = int(now.utcoffset().total_seconds())
    sign  = "+" if total_seconds >= 0 else "-"
    hours = abs(total_seconds) // 3600
    mins  = (abs(total_seconds) % 3600) // 60
    return f"{sign}{hours:02d}:{mins:02d}"


def _range_clause(time_range: str, start_date: str | None, end_date: str | None) -> str:
    """Flux range() for either a relative range (-24h) or a pair of local dates."""
    if start_date and end_date:
        tz = _tz_offset()
        return f"range(start: {start_date}T00:00:00{tz}, stop: {end_date}T23:59:59{tz})"
    return f"range(start: {time_range})"


def get_extremes(
    measurement: str,
    fields:      list[str],
    bounds:      dict[str, tuple[float, float]],
    time_range:  str = "-24h",
    start_date:  str | None = None,
    end_date:    str | None = None,
) -> dict:
    """
    The single highest and lowest RAW reading of each field, with its time.

    Not taken from get_history(): that averages every window, and the average
    of a window can never be higher than the hottest reading inside it. On
    10 Nov 2026 campus reached 40.2 °C at 14:35, yet its best 15-minute mean
    was 39.77 and was stamped 15:00 (aggregateWindow labels a window by its
    END). The card then reported 39.8 °C at 3 PM -- the wrong number at the
    wrong time, on the one day the farm team remembered being over 40.

    Readings outside `bounds` are skipped. The lower bound is EXCLUSIVE: an
    exact 0.0 is what the sensor sends when a read fails (one arrived at
    14:31:52 that same afternoon, mid-heatwave), and as a raw minimum it would
    have become the day's "low".

    Returns { field: {"max": {"time", "value"} | None, "min": ... | None} }.
    """
    plausible = " and ".join(
        f'(r._field != "{f}" or (r._value > {lo} and r._value <= {hi}))'
        for f, (lo, hi) in bounds.items() if f in fields
    ) or "true"

    base = f'''
from(bucket: "{config.INFLUXDB_BUCKET}")
  |> {_range_clause(time_range, start_date, end_date)}
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => {_field_filter(fields)})
  |> toFloat()
  |> filter(fn: (r) => {plausible})
  |> group(columns: ["_field"])
'''
    out: dict = {f: {"max": None, "min": None} for f in fields}
    for which in ("max", "min"):
        try:
            df = _run_query(base + f"  |> {which}()\n")
        except Exception as e:
            print(f"[InfluxDB] get_extremes({which}) failed: {e}")
            continue
        for _, row in df.iterrows():
            out[row["field"]][which] = {
                "time":  row["time"].isoformat(),
                "value": float(row["value"]),
            }
    return out


def get_product_extremes(
    measurement: str,
    a:           str,
    b:           str,
    time_range:  str = "-24h",
    start_date:  str | None = None,
    end_date:    str | None = None,
) -> dict:
    """
    Highest and lowest of a × b, multiplied reading by reading.

    For apparent power (voltage × current). It has to be multiplied BEFORE
    taking the maximum, and per message: the largest volts and the largest
    amps rarely arrive together, and multiplying two 15-minute averages is
    what put the campus Peak draw card at 282 W on a day the meter read
    369.9 W (232.65 V × 1.59 A at 14:11, 11 Nov 2026).

    Both fields come from the same MQTT message, so they share a _time and
    pivot pairs them exactly. A timestamp carrying only one of them is
    dropped rather than paired with a neighbour.
    """
    base = f'''
from(bucket: "{config.INFLUXDB_BUCKET}")
  |> {_range_clause(time_range, start_date, end_date)}
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => r._field == "{a}" or r._field == "{b}")
  |> toFloat()
  |> group()
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> filter(fn: (r) => exists r.{a} and exists r.{b})
  |> map(fn: (r) => ({{_time: r._time, _field: "product", _value: r.{a} * r.{b}}}))
'''
    out: dict = {"max": None, "min": None}
    for which in ("max", "min"):
        try:
            df = _run_query(base + f"  |> {which}()\n")
        except Exception as e:
            print(f"[InfluxDB] get_product_extremes({which}) failed: {e}")
            continue
        if not df.empty:
            row = df.iloc[0]
            out[which] = {"time": row["time"].isoformat(), "value": float(row["value"])}
    return out


def get_history(
    measurement: str,
    fields:      list[str],
    time_range:  str = "-1h",
    aggregation: str = "1m",
    start_date:  str | None = None,   # YYYY-MM-DD absolute start
    end_date:    str | None = None,   # YYYY-MM-DD absolute end
) -> dict:
    """
    Return time-series data suitable for charting.

    `fields` is the farm's own field list (config.FARM_FIELDS[farm]).

    Returns a dict of  { field: [{"time": iso_str, "value": float}, ...] }
    """
    bucket = config.INFLUXDB_BUCKET
    range_clause = _range_clause(time_range, start_date, end_date)

    flux = f'''
from(bucket: "{bucket}")
  |> {range_clause}
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => {_field_filter(fields)})
  |> aggregateWindow(every: {aggregation}, fn: mean, createEmpty: false)
'''
    try:
        df = _run_query(flux)
    except Exception as e:
        print(f"[InfluxDB] get_history failed: {e}")
        return {}

    series: dict = {}
    for field, group in df.groupby("field"):
        series[field] = [
            {"time": row["time"].isoformat(), "value": row["value"]}
            for _, row in group.sort_values("time").iterrows()
        ]
    return series


def get_relay3_raw(
    measurement: str,
    field:       str = "relay3",
    time_range:  str = "-1d",
    start_date:  str | None = None,   # YYYY-MM-DD absolute start
    end_date:    str | None = None,   # YYYY-MM-DD absolute end
) -> pd.DataFrame:
    """
    Return raw (un-aggregated) spray-pump data for spray event detection.
    Aggregation destroys the transitions needed to count spray cycles.
    Accepts either a relative time_range or an absolute start_date/end_date pair.

    `field` is which channel carries the pump, because it is not relay3
    everywhere: Kampot and Kep run a three-relay controller, campus an
    eight-channel one whose pump is CH2 (see config.FARM_SPRAY_FIELD). It was
    hardcoded to "relay3", so on campus this matched nothing and returned an
    empty frame — which is indistinguishable from a farm that genuinely never
    sprayed, and is exactly how campus came to show no sprays, no durations and
    an unshaded chart without a single error anywhere.

    The default keeps every existing caller behaving as before.
    """
    bucket = config.INFLUXDB_BUCKET

    if start_date and end_date:
        tz = _tz_offset()
        range_clause = f"range(start: {start_date}T00:00:00{tz}, stop: {end_date}T23:59:59{tz})"
    else:
        range_clause = f"range(start: {time_range})"

    flux = f'''
from(bucket: "{bucket}")
  |> {range_clause}
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => r._field == "{field}")
'''
    try:
        return _run_query(flux)
    except Exception as e:
        print(f"[InfluxDB] get_relay3_raw failed: {e}")
        return pd.DataFrame(columns=["time", "field", "value"])


def get_raw_fields(
    measurement: str,
    fields:      list[str],
    time_range:  str = "-7d",
    start_date:  str | None = None,   # YYYY-MM-DD absolute start
    end_date:    str | None = None,   # YYYY-MM-DD absolute end
) -> pd.DataFrame:
    """
    Return RAW (un-aggregated) readings for the given fields.

    Deliberately not aggregated: get_history()'s aggregateWindow(mean) is right
    for charting, but it destroys the very things the analytics service needs —
    the shape of the distribution, the true min/max, exceedance counts, and the
    exact transitions that delimit spray events. A 30-day pull at Kampot's ~30 s
    cadence is ~86k rows, which pandas handles comfortably server-side; only the
    computed summaries are ever sent to the browser.

    Returns a tidy DataFrame with columns [time, field, value].
    """
    bucket = config.INFLUXDB_BUCKET

    if start_date and end_date:
        tz = _tz_offset()
        range_clause = f"range(start: {start_date}T00:00:00{tz}, stop: {end_date}T23:59:59{tz})"
    else:
        range_clause = f"range(start: {time_range})"

    flux = f'''
from(bucket: "{bucket}")
  |> {range_clause}
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => {_field_filter(fields)})
'''
    try:
        return _run_query(flux)
    except Exception as e:
        print(f"[InfluxDB] get_raw_fields failed: {e}")
        return pd.DataFrame(columns=["time", "field", "value"])


def get_readings_page(
    measurement: str,
    fields:      list[str],
    start_date:  str,
    end_date:    str,
    before:      str | None = None,   # RFC3339 UTC; only readings strictly older
    limit:       int = 500,
) -> tuple[list[dict], bool]:
    """
    One page of RAW readings, newest first, each reading's fields on one row.

    For the Historical "Readings & Relays" table: a relay is exactly 0 or 1 at
    each reading, so the table can say ON or Off instead of the share of a
    window that get_history()'s mean produces. Paged inside Flux (pivot, sort,
    limit) so a 30-day range (~86k readings at Kampot) never leaves InfluxDB
    whole; `before` is the oldest time of the previous page.

    Returns (rows, has_more). Each row: {"time": iso, field: value, ...}.
    """
    bucket = config.INFLUXDB_BUCKET
    tz = _tz_offset()
    stop = before or f"{end_date}T23:59:59{tz}"
    flux = f'''
from(bucket: "{bucket}")
  |> range(start: {start_date}T00:00:00{tz}, stop: {stop})
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => {_field_filter(fields)})
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> group()
  |> sort(columns: ["_time"], desc: true)
  |> limit(n: {limit + 1})
'''
    try:
        with _client() as api:
            tables = api.query(flux)
    except Exception as e:
        print(f"[InfluxDB] get_readings_page failed: {e}")
        return [], False

    rows: list[dict] = []
    for table in tables:
        for rec in table.records:
            t = pd.Timestamp(rec["_time"]).tz_convert(config.TIMEZONE)
            row = {"time": t.isoformat()}
            for f in fields:
                v = rec.values.get(f)
                row[f] = float(v) if v is not None else None
            rows.append(row)
    return rows[:limit], len(rows) > limit


def get_field_max_by_hour(measurement: str, field: str, start: str) -> pd.DataFrame:
    """
    Hourly maxima of one field, from `start` to now.

    `start` is anything Flux's range() accepts: a relative duration ("-30d") or
    an RFC3339 UTC timestamp ("2026-12-01T03:00:00Z"). Each row is stamped with
    the START of its hour, so grouping rows by date puts an hour on the day it
    happened. Returns [time, field, value].
    """
    bucket = config.INFLUXDB_BUCKET
    flux = f'''
from(bucket: "{bucket}")
  |> range(start: {start})
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => r._field == "{field}")
  |> aggregateWindow(every: 1h, fn: max, createEmpty: false, timeSrc: "_start")
'''
    try:
        return _run_query(flux)
    except Exception as e:
        print(f"[InfluxDB] get_field_max_by_hour failed: {e}")
        return pd.DataFrame(columns=["time", "field", "value"])


def get_temp_at_range_start(measurement: str, window_minutes: float) -> float | None:
    """
    Return the FIRST temperature reading within the last `window_minutes` minutes.
    Used by the alert checker to compare temperature at the start of a spray event
    vs. current temperature to detect whether the spray cooled the farm.
    """
    bucket = config.INFLUXDB_BUCKET
    flux = f'''
from(bucket: "{bucket}")
  |> range(start: -{int(window_minutes + 5)}m)
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => r._field == "temperature")
  |> first()
'''
    try:
        df = _run_query(flux)
        if not df.empty:
            return float(df.iloc[0]["value"])
    except Exception as e:
        print(f"[InfluxDB] get_temp_at_range_start failed: {e}")
    return None


def get_values_at(measurement: str, fields: list[str], at_iso: str) -> dict[str, float]:
    """
    The last reading of each field at or just before `at_iso` (an ISO time,
    e.g. a spray's start_time), looking back at most 10 minutes. Used as the
    "before" values when asking whether a spray cooled the greenhouse or raised
    its humidity. Fields with no reading in that window are left out.
    """
    at = pd.Timestamp(at_iso)
    if at.tzinfo is None:
        at = at.tz_localize(config.TIMEZONE)
    start = (at - pd.Timedelta(minutes=10)).isoformat()
    stop  = (at + pd.Timedelta(seconds=1)).isoformat()
    flux = f'''
from(bucket: "{config.INFLUXDB_BUCKET}")
  |> range(start: time(v: "{start}"), stop: time(v: "{stop}"))
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => {_field_filter(fields)})
  |> last()
'''
    try:
        df = _run_query(flux)
        return {str(r["field"]): float(r["value"]) for _, r in df.iterrows()}
    except Exception as e:
        print(f"[InfluxDB] get_values_at failed: {e}")
        return {}


def get_alerts(latest: dict, temp_warn: float, hum_warn: float) -> list[dict]:
    """
    Derive alert list from the latest readings dict.
    """
    alerts: list[dict] = []

    temp = latest.get("temperature", {}).get("value")
    if temp is not None and temp > temp_warn:
        alerts.append({
            "type":    "warning",
            "field":   "temperature",
            "message": f"Temperature {temp:.1f}°C exceeds threshold ({temp_warn}°C)",
        })

    hum = latest.get("humidity", {}).get("value")
    if hum is not None and hum > hum_warn:
        alerts.append({
            "type":    "warning",
            "field":   "humidity",
            "message": f"Humidity {hum:.1f}% exceeds threshold ({hum_warn}%)",
        })

    return alerts


# ── Water meter ─────────────────────────────────────────────────────────────

WATER_FIELDS = ["water_start_totalizer", "water_last_totalizer", "water_day_consumption"]


def get_water_history(measurement: str, days: int = 30) -> pd.DataFrame:
    """
    Daily water-meter rows for a measurement, newest last.

    A longer range than the sensor queries use on purpose. The flow meter
    publishes only once another cubic metre has been consumed, so -6h would
    usually return nothing at all and
    make a working meter look broken.

    Returns a DataFrame with _time plus whichever of WATER_FIELDS are present,
    or an empty frame when the meter has never published.
    """
    # NO pivot() in the Flux. _run_query reads record["_field"] from every row,
    # and pivot removes that column — so this query always raised KeyError
    # '_field', the caller swallowed it, and the API reported "the meter has
    # not reported yet" whether or not it had. A silent meter hid the fault
    # perfectly; the first real reading would have been the first symptom.
    #
    # Reshaping in pandas instead keeps _run_query's one tidy contract.
    flux = f'''
from(bucket: "{config.INFLUXDB_BUCKET}")
  |> range(start: -{int(days)}d)
  |> filter(fn: (r) => r._measurement == "{measurement}")
  |> filter(fn: (r) => {_field_filter(WATER_FIELDS)})
  |> sort(columns: ["_time"])
'''
    try:
        long = _run_query(flux)
    except Exception as e:
        print(f"[InfluxDB] get_water_history failed: {e}")
        return pd.DataFrame()

    if long.empty:
        return pd.DataFrame()

    # One row per timestamp, one column per field. "last" rather than "mean":
    # these are meter readings, and averaging two of them would invent a
    # number the meter never showed.
    wide = (
        long.pivot_table(index="time", columns="field", values="value", aggfunc="last")
            .reset_index()
            .rename(columns={"time": "_time"})
            .sort_values("_time")
    )
    wide.columns.name = None
    return wide
