"""
Verify the "is it spraying?" features without InfluxDB, Telegram or Node-RED.

    cd backend
    python scripts/verify_spray_watch.py

Covers:
  1. spray_watch.evaluate()     — "hot but not spraying" decision table
  2. spray_watch.threshold()    — which on-point the watch uses, incl. lockout
  3. alert_checker._handle()    — reminder pacing (routine vs. pump-critical)
  4. pump_guard.remind_if_due() — daily lockout reminder and owner escalation
  5. alert_log severity filter  — critical reminders never hidden
  6. spray_log_service.summary  — status from hot days and lockout
  7. per-farm team chats
  8. farmer_weekly.build()      — the owner's Khmer Monday message
  9. owner asked to check the tank as soon as it is suspected
 10-11. spray On/Off/Auto buttons (Kampot, Kep, campus)
 12. Kampot dry-run check: 1 min, no cooling AND no humidity rise

Telegram is stubbed and every file/DB is redirected to a temporary path.
Exits non-zero on any failure, so it can gate a deploy.
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))

import pandas as pd

import config
from services import alert_checker, alert_log_service, pump_guard, spray_log_service, spray_watch

# ── Stubs and temp storage ──────────────────────────────────────────────────
MESSAGES: list[tuple[str, list | None]] = []


def fake_send(text, chat_ids=None):
    MESSAGES.append((text, chat_ids))
    return True


pump_guard.telegram_service.send_message = fake_send
alert_checker.telegram.send_message = fake_send

_tmpdir = tempfile.mkdtemp()
pump_guard._PATH = os.path.join(_tmpdir, "pump_guard.json")
alert_log_service._DB_PATH = os.path.join(_tmpdir, "alerts.db")
spray_log_service._DB_PATH = alert_log_service._DB_PATH
alert_log_service.init_db()
spray_log_service.init_db()

TZ = config.TIMEZONE
ok = True


def check(label, cond):
    global ok
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    ok = ok and cond


def frame(now, minutes, temp, pump_on_at=None, every_s=60):
    rows = []
    t = now - timedelta(minutes=minutes)
    i = 0
    while t <= now:
        v = temp(i) if callable(temp) else temp
        rows.append({"time": t, "field": "temperature", "value": v})
        rows.append({"time": t, "field": "relay3",
                     "value": 1.0 if pump_on_at is not None and i == pump_on_at else 0.0})
        t += timedelta(seconds=every_s)
        i += 1
    return pd.DataFrame(rows)


# ── 1. evaluate() ───────────────────────────────────────────────────────────
print("\n1. Hot but not spraying — decision table")
now = datetime.now(TZ)
check("hot 30 min, pump silent → ACTIVE",
      spray_watch.evaluate(frame(now, 30, 37.0), "relay3", 36.5, 30, now)["active"])
check("hot 30 min, pump closed once → inactive",
      not spray_watch.evaluate(frame(now, 30, 37.0, pump_on_at=10), "relay3", 36.5, 30, now)["active"])
check("only 10 min of data (just back online) → inactive",
      not spray_watch.evaluate(frame(now, 10, 37.0), "relay3", 36.5, 30, now)["active"])
check("hot only 60 % of the time → inactive",
      not spray_watch.evaluate(frame(now, 30, lambda i: 37.0 if i % 5 < 3 else 35.0),
                               "relay3", 36.5, 30, now)["active"])
check("one cool sample in 30 does not reset it → ACTIVE",
      spray_watch.evaluate(frame(now, 30, lambda i: 35.0 if i == 12 else 37.0),
                           "relay3", 36.5, 30, now)["active"])
check("no data → inactive",
      not spray_watch.evaluate(pd.DataFrame(), "relay3", 36.5, 30, now)["active"])

# ── 2. threshold() ──────────────────────────────────────────────────────────
print("\n2. Watch line")
spray_watch.setpoint_service.get = lambda farm: {"3": {"low": 35.76, "high": 35.86}}
check("from the sent band: 35.86 + 0.5 = 36.36",
      spray_watch.threshold("kampot") == (36.36, "setpoint"))
spray_watch.setpoint_service.get = lambda farm: {"3": {"low": 40.5, "high": 41.0}}
check("a lockout band left in the store is ignored → config fallback",
      spray_watch.threshold("kampot") == (config.SPRAY_WATCH["kampot"]["fallback_above_c"], "config"))
spray_watch.setpoint_service.get = lambda farm: {}
check("nothing ever sent → config fallback",
      spray_watch.threshold("kampot")[1] == "config")
check("farm without a watch → None",
      spray_watch.threshold("campus") == (None, None))

locked_at = (datetime.now(TZ) - timedelta(days=5)).replace(hour=11, minute=0)
pump_guard._write({"kampot": {"strikes": 1, "auto_released_at": None, "lockout": {
    "locked_at": locked_at.isoformat(), "relay": 3, "reason": "empty_tank",
    "ran_minutes": 6.0, "temp_at_lock": 36.2, "lockout_low": 40.5, "lockout_high": 41.0,
    "previous": {"low": 35.76, "high": 35.86}, "verified": True, "strike": 1,
    "may_auto_release": False, "cool_since": None}}})
spray_watch.setpoint_service.get = lambda farm: {"3": {"low": 40.5, "high": 41.0}}
check("during a lockout the PRE-lockout band is used",
      spray_watch.threshold("kampot") == (36.36, "setpoint"))
check("check_now stays quiet during a lockout (lockout reminds instead)",
      spray_watch.check_now("kampot")["active"] is False)

# ── 3. Reminder pacing ──────────────────────────────────────────────────────
print("\n3. Reminder pacing")


def run(key, typ, active):
    alert_checker._handle(key=key, farm_id="kampot", alert_type=typ, is_active=active,
                          alert_msg="A", reminder_msg="R", resolved_msg="X")


def count(text):
    return sum(1 for m, _ in MESSAGES if m == text)


MESSAGES.clear()
run("temperature_kampot", "temperature", True)
for _ in range(5):
    run("temperature_kampot", "temperature", True)
check("temperature: 1 alert, 0 reminders in the first cycles", count("A") == 1 and count("R") == 0)
alert_checker._last_notified["temperature_kampot"] -= timedelta(minutes=61)
run("temperature_kampot", "temperature", True)
run("temperature_kampot", "temperature", True)
check("temperature: exactly 1 reminder after an hour", count("R") == 1)
run("temperature_kampot", "temperature", False)
check("resolved is still sent", count("X") == 1)

MESSAGES.clear()
run("spray_long_kampot", "empty_tank", True)
run("spray_long_kampot", "empty_tank", True)
run("spray_long_kampot", "empty_tank", True)
check("empty tank (pump running dry): reminds EVERY cycle", count("R") == 2)
run("spray_long_kampot", "empty_tank", False)

# ── 4. Daily lockout reminder ──────────────────────────────────────────────
print("\n4. Daily lockout reminder")
real_now = pump_guard._now
fake_clock = [datetime.now(TZ).replace(hour=7, minute=30)]
pump_guard._now = lambda: fake_clock[0]
config.FARM_OWNER_CHAT_IDS["kampot"] = []
MESSAGES.clear()

check("before the reminder hour → nothing", pump_guard.remind_if_due("kampot") is False)
fake_clock[0] = fake_clock[0].replace(hour=config.LOCKOUT_REMINDER_HOUR, minute=5)
check("at the reminder hour → sent", pump_guard.remind_if_due("kampot") is True)
check("names the day count", "day 5" in MESSAGES[-1][0])
check("no owner configured → says so", "No farm owner chat" in MESSAGES[-1][0])
check("same day again → not repeated", pump_guard.remind_if_due("kampot") is False)

fake_clock[0] += timedelta(days=1)
config.FARM_OWNER_CHAT_IDS["kampot"] = ["111"]
MESSAGES.clear()
check("next day → sent again", pump_guard.remind_if_due("kampot") is True)
check("escalated: team AND owner chat",
      len(MESSAGES) == 2 and MESSAGES[0][1] is None and MESSAGES[1][1] == ["111"])
check("the owner's copy is Khmer, about the tank only (no Control page)",
      "ធុងទឹក" in MESSAGES[1][0] and "Control" not in MESSAGES[1][0])

d = pump_guard._load()
d["kampot"]["lockout"]["locked_at"] = fake_clock[0].replace(hour=7).isoformat()
d["kampot"]["lockout"].pop("last_reminded_on", None)
pump_guard._write(d)
check("locked earlier today → no reminder (the lockout message was today's)",
      pump_guard.remind_if_due("kampot") is False)

d["kampot"]["lockout"]["locked_at"] = (fake_clock[0] - timedelta(days=1)).isoformat()
pump_guard._write(d)
MESSAGES.clear()
pump_guard.remind_if_due("kampot")
check("day 1 → team only, below the escalation threshold",
      len(MESSAGES) == 1 and MESSAGES[0][1] is None)
pump_guard._now = real_now

# ── 5. Alert log severity ──────────────────────────────────────────────────
print("\n5. Alert log severity filter")
for t, e in [("temperature", "alert"), ("temperature", "reminder"), ("humidity", "reminder"),
             ("pump_lockout", "alert"), ("pump_lockout", "reminder"), ("not_spraying", "alert")]:
    alert_log_service.log_alert(farm_id="kampot", alert_type=t, event=e, message="t")
crit = alert_log_service.get_logs("kampot", severity="critical", days=1)
warn = alert_log_service.get_logs("kampot", severity="warning", hide_reminders=True, days=1)
allr = alert_log_service.get_logs("kampot", hide_reminders=True, days=1)
check("critical tab holds lockout + not-spraying only",
      {r["alert_type"] for r in crit} <= set(alert_log_service.CRITICAL_TYPES))
check("hide_reminders drops warning reminders",
      all(r["event"] != "reminder" for r in warn))
check("hide_reminders KEEPS the lockout reminder",
      any(r["alert_type"] == "pump_lockout" and r["event"] == "reminder" for r in allr))
both = alert_log_service.get_logs("kampot", event="alert,resolved", days=1)
check("event=alert,resolved returns both, and no reminders",
      {r["event"] for r in both} == {"alert", "resolved"})
two = alert_log_service.get_logs("kampot", alert_type="temperature,not_spraying", days=1)
check("type=temperature,not_spraying returns exactly those two types",
      {r["alert_type"] for r in two} == {"temperature", "not_spraying"})
check("a single value still works as before",
      {r["alert_type"] for r in alert_log_service.get_logs("kampot", alert_type="humidity", days=1)} == {"humidity"})
sc = alert_log_service.severity_counts("kampot", 1)
check("tab counts match", sc["critical"] == len(crit) and sc["warning"] == len(warn))

# ── 6. Spray log status ─────────────────────────────────────────────────────
print("\n6. Last-spray status")
with spray_log_service._conn() as con:
    con.execute("INSERT INTO spray_sync (farm_id, record_since, hot_days_since) VALUES ('kep', '2026-11-20T00:00:00Z', 17)")
    con.execute("INSERT INTO spray_sync (farm_id, record_since, hot_days_since) VALUES ('campus', '2026-11-20T00:00:00Z', 0)")
check("17 hot days, no lockout → alarm", spray_log_service.summary("kep")["status"] == "alarm")
check("0 hot days → ok", spray_log_service.summary("campus")["status"] == "ok")
check("active lockout → locked", spray_log_service.summary("kampot")["status"] == "locked")

# ── 7. One chat per farm ────────────────────────────────────────────────────
print("\n7. Per-farm team chats")
config.FARM_TEAM_CHAT_IDS["kampot"] = ["kampot-group"]
config.FARM_TEAM_CHAT_IDS["campus"] = []
MESSAGES.clear()
alert_checker._handle(key="temperature_kampot2", farm_id="kampot", alert_type="temperature",
                      is_active=True, alert_msg="K", reminder_msg="R", resolved_msg="X")
alert_checker._handle(key="temperature_campus2", farm_id="campus", alert_type="temperature",
                      is_active=True, alert_msg="C", reminder_msg="R", resolved_msg="X")
check("Kampot alert goes to Kampot's own chat",
      ("K", ["kampot-group"]) in MESSAGES)
check("a farm without its own chat falls back to the shared team chat",
      ("C", None) in MESSAGES)
config.FARM_TEAM_CHAT_IDS["kampot"] = []

# ── 8. Farmer weekly message ────────────────────────────────────────────────
print("\n8. Farmer weekly message (Khmer)")
from services import farmer_weekly


def week(sprays=3, empty_tank=0, peak=36.0, days_with_data=7):
    t = {"sprays": sprays, "spray_days": min(sprays, 7), "spray_minutes": 42.0,
         "peak_temp": peak, "peak_date": "2026-12-19", "peak_at": "14:16",
         "days_with_data": days_with_data,
         "alerts_by_type": {"empty_tank": empty_tank} if empty_tank else {}}
    return {"start": "2026-12-13", "end": "2026-12-19", "days": [],
            "this_week": t, "last_week": dict(t, peak_temp=35.0)}


real_build, real_state = farmer_weekly.weekly_summary.build, farmer_weekly.pump_guard.state
farmer_weekly.pump_guard.state = lambda farm: None
farmer_weekly.weekly_summary.build = lambda farm, end_day=None: week()
from datetime import date as _date
txt = farmer_weekly.build("kampot", end_day=_date(2026, 12, 19))
check("normal week: sprayed days, hottest day, nothing to do",
      "បានបាញ់ ៣ ថ្ងៃ" in txt and "៣៦.០ °C" in txt and "មិនមានអ្វីត្រូវធ្វើទេ" in txt)
check("Khmer digits only, no Western digits",
      not any(c.isdigit() and c.isascii() for c in txt))
check("no team-only matters (relay, setpoint, data gaps)",
      all(w not in txt.lower() for w in ("relay", "setpoint", "data", "control")))
farmer_weekly.weekly_summary.build = lambda farm, end_day=None: week(empty_tank=2)
txt = farmer_weekly.build("kampot", end_day=_date(2026, 12, 19))
check("empty tank twice → says how often, asks the owner to go and check each time",
      "ប្រហែលជាអស់ទឹក ២ ដង" in txt and "សូមទៅពិនិត្យធុងទឹក" in txt)
farmer_weekly.pump_guard.state = lambda farm: {"locked_at": "2026-12-15T11:00:00+07:00"}
txt = farmer_weekly.build("kampot", end_day=_date(2026, 12, 19))
check("locked out → check the tank: fill it if empty, tell the team if not",
      "សូមទៅពិនិត្យធុងទឹក" in txt and "សូមចាក់ទឹកបំពេញធុង" in txt and "នៅមានទឹក" in txt)
farmer_weekly.weekly_summary.build = lambda farm, end_day=None: week(days_with_data=0)
check("no data all week → not sent (a lost connection is the team's problem)",
      farmer_weekly.has_data("kampot", end_day=_date(2026, 12, 19)) is False)
farmer_weekly.weekly_summary.build, farmer_weekly.pump_guard.state = real_build, real_state

# ── 9. Owner asked to check the tank, as soon as it is suspected ─────────────
print("\n9. Owner asked to go and check the tank")
farmer_weekly.telegram_service.send_message = fake_send
locked_txt = farmer_weekly.check_tank_message("kampot", locked=True)
open_txt = farmer_weekly.check_tank_message("kampot", locked=False)
check("says it is a guess, asks to check in person, both outcomes covered",
      all(w in locked_txt for w in ("ប្រហែលជា", "សូមទៅពិនិត្យធុងទឹកផ្ទាល់",
                                     "បើធុងអស់ទឹក", "បើធុងនៅមានទឹក")))
check("locked version says the pump was turned off; the other does not",
      "ត្រូវបានបិទ" in locked_txt and "ត្រូវបានបិទ" not in open_txt)
check("no Western digits and no team words in either",
      all(not any(c.isdigit() and c.isascii() for c in t)
          and all(w not in t.lower() for w in ("relay", "setpoint", "control"))
          for t in (locked_txt, open_txt)))
check("day count shown in Khmer on the reminder",
      "៣ ថ្ងៃ" in farmer_weekly.check_tank_message("kampot", locked=True, days_locked=3))

config.FARM_OWNER_CHAT_IDS["kampot"] = ["111"]
farmer_weekly.pump_guard.state = lambda farm: None
alert_checker._owner_told.clear()
MESSAGES.clear()
first = alert_checker._ask_owner_to_check_tank("spray_long_kampot", "kampot", "empty_tank")
again = alert_checker._ask_owner_to_check_tank("spray_long_kampot", "kampot", "empty_tank")
check("first empty-tank cycle → owner's chat only, once per episode",
      first and not again and MESSAGES == [(open_txt, ["111"])])
check("a long spray that IS cooling → owner not bothered",
      alert_checker._ask_owner_to_check_tank("spray_long_kep", "kep", "long_spray") is False)
alert_checker._owner_told.discard("spray_long_kampot")      # episode ended
MESSAGES.clear()
farmer_weekly.pump_guard.state = lambda farm: {"locked_at": "x"}
check("next episode → asked again, with the pump-off wording",
      alert_checker._ask_owner_to_check_tank("spray_long_kampot", "kampot", "empty_tank")
      and MESSAGES == [(locked_txt, ["111"])])
config.FARM_OWNER_CHAT_IDS["kampot"] = []
alert_checker._owner_told.clear()
check("no owner chat set → nothing sent, no fallback to the team chat",
      alert_checker._ask_owner_to_check_tank("spray_long_kampot", "kampot", "empty_tank") is False
      and len(MESSAGES) == 1)
farmer_weekly.pump_guard.state = real_state

# ── 10. One-click spraying ON / OFF ─────────────────────────────────────────
print("\n10. Spray switch")
import importlib
from services import setpoint_service, spray_switch
importlib.reload(setpoint_service)                  # undo section 2's stubbed get()
setpoint_service._PATH = os.path.join(_tmpdir, "setpoints.json")
spray_switch._PATH = os.path.join(_tmpdir, "spray_switch.json")
SENT: list[tuple] = []


def fake_send_setpoint(farm, relay, low, high):
    SENT.append((farm, relay, low, high))
    setpoint_service.save(farm, relay, low, high)


real_send_sp = pump_guard._send_setpoint
pump_guard._send_setpoint = fake_send_setpoint
pump_guard._write({})                               # no lockout
config.FARM_TEAM_CHAT_IDS["kampot"] = []
setpoint_service.save("kampot", 3, 35.76, 35.86)

check("normal band in force → AUTO", spray_switch.state("kampot")["mode"] == "auto")
MESSAGES.clear()
st = spray_switch.set_mode("kampot", "off", "dara")
check("OFF sends the out-of-reach band to relay 3",
      SENT[-1] == ("kampot", 3, *spray_switch.OFF_BAND) and st["mode"] == "off" and st["by"] == "dara")
check("OFF remembers the normal band", st["normal"] == {"low": 35.76, "high": 35.86})
check("team told who switched it, in the farm's chat",
      len(MESSAGES) == 1 and "OFF" in MESSAGES[0][0] and "dara" in MESSAGES[0][0])
check("while OFF, the hot-but-not-spraying line still uses the normal band (35.86 + 0.5)",
      spray_watch.threshold("kampot") == (36.36, "setpoint"))
st = spray_switch.set_mode("kampot", "on", "dara")
check("ON sends the band below any temperature, so it sprays now",
      SENT[-1] == ("kampot", 3, *spray_switch.ON_BAND) and st["mode"] == "on")
check("ON goes straight from OFF, and still remembers the normal band",
      st["normal"] == {"low": 35.76, "high": 35.86})
check("spray alerts during ON say it was switched on by hand",
      "by hand" in spray_switch.hand_note("kampot") and "dara" in spray_switch.hand_note("kampot"))
check("while ON, the hot line is still the normal band, not 20.1 + 0.5",
      spray_watch.threshold("kampot") == (36.36, "setpoint"))
st = spray_switch.set_mode("kampot", "auto", "dara")
check("AUTO restores exactly the normal band",
      SENT[-1] == ("kampot", 3, 35.76, 35.86) and st["mode"] == "auto")
check("no hand note once back in AUTO", spray_switch.hand_note("kampot") == "")

setpoint_service.save("kampot", 3, 35.5, 35.6)      # someone types a new value
check("a value typed in Setpoint Programming afterwards is the new normal",
      spray_switch.state("kampot")["normal"] == {"low": 35.5, "high": 35.6})

spray_switch.set_mode("kampot", "on", "dara")
config.DRY_RUN_PROTECTION["kampot"]["enabled"] = True
pump_guard.consider("kampot", "empty_tank", 6.0, 36.0)
lock = pump_guard.state("kampot")
check("a dry run during ON locks out, and records the normal band to restore (never ON)",
      lock and lock["previous"] == {"low": 35.5, "high": 35.6})
try:
    spray_switch.set_mode("kampot", "on", "dara")
    refused = False
except ValueError:
    refused = True
check("locked out → the switch refuses (release the lockout first)", refused)
pump_guard._write({})

spray_switch._write({})
setpoint_service._write({"kampot": {"3": {"low": 44.5, "high": 45.0, "updated_at": "x"}}})
try:
    spray_switch.set_mode("kampot", "auto", "dara")
    refused = False
except ValueError:
    refused = True
check("no normal band known → AUTO refuses rather than guessing one", refused)
spray_switch._write({})
setpoint_service._write({})
try:
    spray_switch.set_mode("kampot", "off", "dara")
    refused = False
except ValueError:
    refused = True
check("…and OFF refuses too, so the pump can never be switched off with no way back", refused)
check("every farm has the switch, campus included", all(spray_switch.supported(f) for f in ("kampot", "kep", "campus")))

# The switch and Setpoint Programming share R3's band, so they cannot disagree.
spray_switch._write({})
setpoint_service._write({})
setpoint_service.save("kampot", 3, 35.76, 35.86)
spray_switch.remember_normal("kampot", 35.76, 35.86)          # sent from Setpoint Programming
setpoint_service.save("kampot", 3, 41.0, 42.0)                # then stopped the old way, by hand
spray_switch.remember_normal("kampot", 41.0, 42.0)
st = spray_switch.state("kampot")
check("a high band typed by hand reads as OFF on the switch", st["mode"] == "off")
check("…and AUTO still knows the normal band to go back to",
      st["normal"] == {"low": 35.76, "high": 35.86})
spray_switch.set_mode("kampot", "auto", "dara")
check("AUTO from there restores the normal band", SENT[-1] == ("kampot", 3, 35.76, 35.86))
setpoint_service.save("kampot", 3, 20.5, 21.0)                # forced on the old way, by hand
spray_switch.remember_normal("kampot", 20.5, 21.0)
st = spray_switch.state("kampot")
check("a low band typed by hand reads as ON, and is not taken as the normal band",
      st["mode"] == "on" and st["normal"] == {"low": 35.76, "high": 35.86})
check("the lockout band counts as OFF too (never measured against or restored)",
      spray_switch.is_off({"low": 40.5, "high": 41.0}) and not spray_switch.is_manual({"low": 35.76, "high": 35.86}))
pump_guard._send_setpoint = real_send_sp

# ── 11. Spray buttons on PP Campus (zone 2 of the six-value publish) ────────
print("\n11. Spray switch on PP Campus")
import json as _json
from services import mqtt_publish_service
PUBLISHED: list[dict] = []
real_publish = mqtt_publish_service.publish
mqtt_publish_service.publish = lambda topic, payload, timeout=5.0: PUBLISHED.append(dict(payload))
spray_switch._CAMPUS_REPORTED = os.path.join(_tmpdir, "campus_reported.json")
spray_switch._write({})
setpoint_service._write({})

try:
    spray_switch.set_mode("campus", "off", "dara")
    refused = False
except ValueError:
    refused = True
check("nothing known about campus yet → refuses (would publish guessed values)", refused and not PUBLISHED)

for zone, (lo, hi) in {1: (23.0, 24.5), 2: (25.0, 26.0), 3: (40.0, 60.0)}.items():
    setpoint_service.save("campus", zone, lo, hi)
st = spray_switch.state("campus")
check("campus reads AUTO from CH2's band, unprotected, channel CH2",
      st["mode"] == "auto" and st["normal"] == {"low": 25.0, "high": 26.0}
      and st["protected"] is False and st["channel"] == "CH2")
check("Kampot is the protected one", spray_switch.protected("kampot") and not spray_switch.protected("kep"))

# The controller reports a newer zone 1 than the dashboard last sent.
with open(spray_switch._CAMPUS_REPORTED, "w") as f:
    _json.dump({"relay_setpoints": {"reported_at": datetime.now(TZ).isoformat(), "values": {
        "temp_low1": 22.0, "temp_high1": 23.5, "temp_low2": 25.0, "temp_high2": 26.0,
        "hum_low3": 40.0, "hum_high3": 60.0}}}, f)
st = spray_switch.set_mode("campus", "off", "dara")
p = PUBLISHED[-1]
check("OFF publishes all six, CH2 out of reach",
      (p["temp_low2"], p["temp_high2"]) == spray_switch.OFF_BAND and len(p) == 6)
check("…and the other five are what the controller runs (its newer report), untouched",
      (p["temp_low1"], p["temp_high1"], p["hum_low3"], p["hum_high3"]) == (22.0, 23.5, 40.0, 60.0))
check("campus now reads OFF", st["mode"] == "off")
st = spray_switch.set_mode("campus", "on", "dara")
check("ON publishes CH2 below any temperature",
      (PUBLISHED[-1]["temp_low2"], PUBLISHED[-1]["temp_high2"]) == spray_switch.ON_BAND and st["mode"] == "on")
spray_switch.campus_values_sent(PUBLISHED[-1])            # Auto Setpoints echo of the ON band
check("an ON band sent from Auto Setpoints is not taken as the normal band",
      spray_switch.state("campus")["normal"] == {"low": 25.0, "high": 26.0})
st = spray_switch.set_mode("campus", "auto", "dara")
check("AUTO restores CH2's normal band",
      (PUBLISHED[-1]["temp_low2"], PUBLISHED[-1]["temp_high2"]) == (25.0, 26.0) and st["mode"] == "auto")
mqtt_publish_service.publish = real_publish

# ── 12. Empty tank = no cooling AND no humidity rise, after 1 min at Kampot ──
print("\n12. Kampot dry-run check: 1 min, temperature and humidity")
from services import influxdb_service as _db

check("Kampot's limit is 1 min; Kep and campus keep the shared limit",
      config.max_spray_minutes("kampot") == 1.0
      and config.max_spray_minutes("kep") == config.MAX_SPRAY_MINUTES
      and config.max_spray_minutes("campus") == config.MAX_SPRAY_MINUTES)
check("only the protected farm gets the 1-minute check",
      alert_checker.fast_spray_farms() == (["kampot"] if config.DRY_RUN_PROTECTION["kampot"]["enabled"] else []))

v = alert_checker._water_verdict
check("no cooling, no humidity rise -> empty tank", v(35.9, 36.0, 60.0, 60.5)[0] == "empty_tank")
check("humidity rose 2+ points -> water is coming out", v(35.9, 36.0, 60.0, 62.5)[0] == "long_spray")
check("cooled 1 C -> water is coming out", v(36.0, 34.9, 60.0, 60.0)[0] == "long_spray")
check("no humidity reading -> temperature alone decides", v(35.9, 36.0, None, None)[0] == "empty_tank")
check("no temperature comparison -> never empty tank", v(None, 36.0, 60.0, 60.0)[0] == "long_spray")
check("zero rows (sensor dropout) are not compared", v(0.0, 36.0, 60.0, 60.0)[0] == "long_spray")

CALLS = []
_real = (_db.get_relay3_raw, _db.get_values_at, pump_guard.consider, pump_guard.verify,
         pump_guard.maybe_auto_release, alert_checker._ask_owner_to_check_tank)
pump_guard.consider = lambda *a, **k: CALLS.append((a, k))
pump_guard.verify = lambda *a, **k: None
pump_guard.maybe_auto_release = lambda *a, **k: None
alert_checker._ask_owner_to_check_tank = lambda *a, **k: False
_db.get_values_at = lambda m, f, at: {"temperature": 35.9, "humidity": 60.0}


def pump_on_for(minutes):
    now = pd.Timestamp.now(tz=TZ)
    times = [now - pd.Timedelta(seconds=30 * i) for i in range(20, -1, -1)]
    start = now - pd.Timedelta(minutes=minutes)
    return pd.DataFrame({"time": times, "field": "relay3",
                         "value": [1.0 if t >= start else 0.0 for t in times]})


def spray_check(minutes, temp, hum):
    CALLS.clear()
    alert_checker._active.clear()
    _db.get_relay3_raw = lambda *a, **k: pump_on_for(minutes)
    alert_checker._check_spray("kampot", "PepperFarmData", "Kampot Farm", "now", temp, hum)
    return CALLS[0] if CALLS else None


check("0.5 min of spraying: not yet judged", spray_check(0.5, 36.0, 60.0) is None)
c = spray_check(3.0, 36.0, 60.5)
check("3 min, no cooling, no humidity rise: guard told empty tank, with the pump's run time",
      c is not None and c[0][1] == "empty_tank" and 2.5 <= c[1]["ran_minutes"] <= 3.0)
c = spray_check(3.0, 36.0, 63.0)
check("3 min, humidity up 3 points: not an empty tank", c is not None and c[0][1] == "long_spray")
msg = MESSAGES[-1][0]
check("the alert shows the 1 min limit and the humidity", "Max: 1 min" in msg and "Humidity" in msg)

(_db.get_relay3_raw, _db.get_values_at, pump_guard.consider, pump_guard.verify,
 pump_guard.maybe_auto_release, alert_checker._ask_owner_to_check_tank) = _real
alert_checker._active.clear()

# ── 13. One group, one topic per farm ───────────────────────────────────────
print("\n13. Telegram topics")
from services.telegram_service import _target
check("GROUP:TOPIC posts into that topic",
      _target("-1001234567890:5") == {"chat_id": "-1001234567890", "message_thread_id": 5})
check("a plain chat ID still works", _target("644817923") == {"chat_id": "644817923"})

from services import telegram_service as _tg
_saved = (config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID, dict(config.FARM_TEAM_CHAT_IDS))
config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID = "token", ""
config.FARM_TEAM_CHAT_IDS.update({"kampot": ["-100123:5"], "kep": [], "campus": []})
check("token + farm topics, no shared chat: configured (Settings must not say Not configured)",
      _tg.is_configured() and not _tg.has_shared_chat())
config.FARM_TEAM_CHAT_IDS.update({"kampot": []})
check("token alone: not configured", not _tg.is_configured())
config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID = _saved[0], _saved[1]
config.FARM_TEAM_CHAT_IDS.clear(); config.FARM_TEAM_CHAT_IDS.update(_saved[2])

print("\nALL PASS" if ok else "\nSOMETHING FAILED")
sys.exit(0 if ok else 1)
