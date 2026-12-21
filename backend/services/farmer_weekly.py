"""
Weekly Telegram message for farm owners, in Khmer.

Written for a farmer reading on a phone, not for the team:
  - three short parts: did it spray, how hot did it get, what do I need to do;
  - only actions the owner can take (go and check the tank, fill it or tell
    the team). Problems the team handles
    (relay, setpoint, lost connection, short data days) are left out on
    purpose; the team sees those in its own summary;
  - Khmer words, Khmer digits, Khmer day and month names.

Sent on Monday morning about the seven days before, to the farm's owner chats
only (config.FARM_OWNER_CHAT_IDS). Each farm is its own message.

Telegram legacy Markdown: * is bold, so no * or _ in free text.
The wording should be checked by a native speaker before it goes to owners.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import config
from services import pump_guard, telegram_service, weekly_summary

_DIGITS = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
_DAYS = ["ច័ន្ទ", "អង្គារ", "ពុធ", "ព្រហស្បតិ៍", "សុក្រ", "សៅរ៍", "អាទិត្យ"]
_MONTHS = ["មករា", "កុម្ភៈ", "មីនា", "មេសា", "ឧសភា", "មិថុនា",
           "កក្កដា", "សីហា", "កញ្ញា", "តុលា", "វិច្ឆិកា", "ធ្នូ"]
FARM_NAME_KM = {"kampot": "កសិដ្ឋានកំពត", "kep": "កសិដ្ឋានកែប"}

_TEAM_WATCHING = "ក្រុមការងាររបស់យើងតាមដានប្រព័ន្ធជារៀងរាល់ថ្ងៃ។"


def kh(value) -> str:
    """Western digits to Khmer digits: 37.5 -> ៣៧.៥"""
    return str(value).translate(_DIGITS)


def kh_day(d: date) -> str:
    """ថ្ងៃសុក្រ ទី១៩"""
    return f"ថ្ងៃ{_DAYS[d.weekday()]} ទី{kh(d.day)}"


def kh_range(start: date, end: date) -> str:
    """ពីថ្ងៃទី១៤ ដល់ថ្ងៃទី២០ ខែធ្នូ ឆ្នាំ២០២៦"""
    if start.month == end.month:
        return (f"ពីថ្ងៃទី{kh(start.day)} ដល់ថ្ងៃទី{kh(end.day)} "
                f"ខែ{_MONTHS[end.month - 1]} ឆ្នាំ{kh(end.year)}")
    return (f"ពីថ្ងៃទី{kh(start.day)} ខែ{_MONTHS[start.month - 1]} "
            f"ដល់ថ្ងៃទី{kh(end.day)} ខែ{_MONTHS[end.month - 1]} ឆ្នាំ{kh(end.year)}")


def farm_name(farm_id: str) -> str:
    return FARM_NAME_KM.get(farm_id, config.FARMS[farm_id]["display_name"])


def _minutes(m: float) -> str:
    if m < 120:
        return f"{kh(round(m))} នាទី"
    return f"{kh(round(m / 60, 1))} ម៉ោង"


def check_tank_message(farm_id: str, locked: bool, days_locked: int | None = None) -> str:
    """
    Ask the owner to go and look at the tank.

    "Empty tank" is a guess: the pump ran long and the greenhouse did not cool.
    Nothing here can see the water. The owner is the one person who can, so
    the message asks them to check, and says what to do either way: empty means
    fill it; still full means something else is wrong, which the team fixes.
    """
    if locked:
        since = f" អស់រយៈពេល {kh(days_locked)} ថ្ងៃហើយ" if days_locked else ""
        what = (f"ប្រព័ន្ធគិតថា ធុងទឹកប្រហែលជាអស់ទឹក។ "
                f"ម៉ាស៊ីនបាញ់ទឹកត្រូវបានបិទ ដើម្បីការពារម៉ាស៊ីន{since}។")
    else:
        what = ("ប្រព័ន្ធគិតថា ធុងទឹកប្រហែលជាអស់ទឹក "
                "(ម៉ាស៊ីនបាញ់ទឹកដំណើរការយូរ តែកម្តៅមិនចុះ)។")
    lines = [
        f"⚠️ *{farm_name(farm_id)}*",
        what,
        "",
        "ប្រព័ន្ធមើលមិនឃើញទឹកក្នុងធុងទេ ដូច្នេះ *សូមទៅពិនិត្យធុងទឹកផ្ទាល់*៖",
        "👉 បើធុងអស់ទឹក៖ សូមចាក់ទឹកបំពេញធុង រួចប្រាប់ក្រុមការងារ។",
        "👉 បើធុងនៅមានទឹក៖ សូមប្រាប់ក្រុមការងារភ្លាមៗ។",
    ]
    if locked:
        lines.append("ក្រុមការងារនឹងបើកម៉ាស៊ីនវិញ បន្ទាប់ពីលោកអ្នកប្រាប់។")
    return "\n".join(lines)


def tell_owner_check_tank(farm_id: str) -> bool:
    """
    Send check_tank_message to the farm's owners, once per empty-tank episode
    (the alert checker decides when). Says whether the pump is locked out right
    now. Returns False when no owner chat is set or the send failed.
    """
    owners = config.FARM_OWNER_CHAT_IDS.get(farm_id) or []
    if not owners:
        return False
    locked = pump_guard.state(farm_id) is not None
    return telegram_service.send_message(check_tank_message(farm_id, locked), chat_ids=owners)


def build(farm_id: str, end_day: date | None = None) -> str:
    """The owner's message for the 7 days ending on end_day (default: yesterday)."""
    end_day = end_day or (datetime.now(config.TIMEZONE) - timedelta(days=1)).date()
    s = weekly_summary.build(farm_id, end_day=end_day)
    t, p = s["this_week"], s["last_week"]
    start = date.fromisoformat(s["start"])

    lines = [
        "📋 *សេចក្តីសង្ខេបប្រចាំសប្តាហ៍*",
        f"*{farm_name(farm_id)}*",
        kh_range(start, end_day),
        "",
        "💧 *ការបាញ់ទឹក*",
    ]
    if t["sprays"]:
        lines.append(
            f"ម៉ាស៊ីនបាញ់ទឹកបានបាញ់ {kh(t['spray_days'])} ថ្ងៃ ក្នុងចំណោម ៧ ថ្ងៃ "
            f"(សរុប {_minutes(t['spray_minutes'])})។"
        )
    else:
        lines.append("សប្តាហ៍នេះ ម៉ាស៊ីនមិនបានបាញ់ទឹកទេ។")

    lines += ["", "🌡 *កម្តៅ*"]
    if t["peak_temp"] is not None:
        peak = kh("%.1f" % t["peak_temp"])
        lines.append(
            f"ថ្ងៃក្តៅបំផុត៖ {kh_day(date.fromisoformat(t['peak_date']))} "
            f"— {peak} °C (ម៉ោង {kh(t['peak_at'])})"
        )
        if p["peak_temp"] is not None:
            lines.append(f"សប្តាហ៍មុន ក្តៅបំផុត {kh('%.1f' % p['peak_temp'])} °C")
    else:
        lines.append("មិនមានទិន្នន័យកម្តៅទេ សប្តាហ៍នេះ។")

    # Only what the owner can do: look at the tank, and fill it or tell us.
    # Everything else is the team's.
    todo: list[str] = []
    lock = pump_guard.state(farm_id)
    if lock:
        todo.append("ម៉ាស៊ីនបាញ់ទឹកកំពុងត្រូវបានបិទ ព្រោះប្រព័ន្ធគិតថា ធុងទឹកប្រហែលជាអស់ទឹក។ "
                    "សូមទៅពិនិត្យធុងទឹក៖ បើអស់ទឹក សូមចាក់ទឹកបំពេញធុង។ "
                    "បើនៅមានទឹក សូមប្រាប់ក្រុមការងារ។")
    else:
        empties = t["alerts_by_type"].get("empty_tank", 0)
        if empties:
            todo.append(f"ប្រព័ន្ធបានជូនដំណឹងថា ធុងទឹកប្រហែលជាអស់ទឹក {kh(empties)} ដង "
                        "ក្នុងសប្តាហ៍នេះ។ រាល់ពេលទទួលបានដំណឹងនេះ "
                        "សូមទៅពិនិត្យធុងទឹកនៅកសិដ្ឋាន។")

    lines += ["", "✅ *អ្វីដែលលោកអ្នកត្រូវធ្វើ*" if not todo else "⚠️ *អ្វីដែលលោកអ្នកត្រូវធ្វើ*"]
    lines += [f"👉 {x}" for x in todo] or ["មិនមានអ្វីត្រូវធ្វើទេ។"]
    lines += ["", _TEAM_WATCHING]
    return "\n".join(lines)


def has_data(farm_id: str, end_day: date | None = None) -> bool:
    """
    False when the farm sent nothing all week. Then there is nothing true to
    tell the owner ("did not spray" would be a guess), and a lost connection is
    the team's problem, so no message goes out.
    """
    end_day = end_day or (datetime.now(config.TIMEZONE) - timedelta(days=1)).date()
    return weekly_summary.build(farm_id, end_day=end_day)["this_week"]["days_with_data"] > 0


def send_farmer_weekly() -> None:
    """Scheduler entry point: one message per farm, to that farm's owners only."""
    for farm_id, owners in config.FARM_OWNER_CHAT_IDS.items():
        if not owners or farm_id not in config.FARMS:
            continue
        try:
            if not has_data(farm_id):
                print(f"[FarmerWeekly] {farm_id}: no data all week, not sent")
                continue
            telegram_service.send_message(build(farm_id), chat_ids=owners)
            print(f"[FarmerWeekly] {farm_id}: sent to {len(owners)} chat(s)")
        except Exception as exc:
            print(f"[FarmerWeekly] {farm_id}: failed: {exc}")
