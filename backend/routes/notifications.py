"""
/api/notifications — alert status, history, test, and persistent log
"""
import csv
import io
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query, Response

import config
from services import auth_service
from services import telegram_service as telegram
from services import alert_checker
from services import alert_log_service as alert_log
from services import daily_digest, farmer_weekly

router = APIRouter(
    prefix="/api/notifications",
    tags=["notifications"],
    dependencies=[Depends(auth_service.require_auth)],
)


@router.get("/status")
def get_status() -> dict:
    """Return notification configuration and last-alert timestamps."""
    return alert_checker.get_status()


@router.get("/history")
def get_history() -> dict:
    """Return the last 50 alerts that were sent (in-memory, resets on restart)."""
    return {"alerts": alert_checker.get_history()}


@router.post("/test")
def send_test(
    farm:   str | None = None,
    target: str = "team",
    _user:  dict = Depends(auth_service.require_write_access),
) -> dict:
    """
    Send a test Telegram message to verify the integration.

    No farm: the shared team chat (TELEGRAM_CHAT_ID), as before.
    farm=kampot: that farm's team chat (TELEGRAM_CHAT_KAMPOT, or the shared one
    if it is not set). farm=kampot&target=owner: the owner chat
    (TELEGRAM_OWNER_CHAT_KAMPOT), in Khmer. Lets each chat id be checked as it
    is added, instead of waiting for a real alert.
    """
    if farm is not None:
        if farm not in config.FARMS:
            raise HTTPException(status_code=400, detail=f"Unknown farm '{farm}'")
        name = config.FARMS[farm].get("display_name", farm)
        if target == "owner":
            owners = config.FARM_OWNER_CHAT_IDS.get(farm) or []
            if not owners:
                return {"success": False,
                        "detail": f"No owner chat set. Add TELEGRAM_OWNER_CHAT_{farm.upper()} to backend/.env and restart."}
            ok = telegram.send_message(
                f"✅ *{farmer_weekly.farm_name(farm)}*\nសារសាកល្បង៖ ប្រព័ន្ធអាចផ្ញើសារមកលោកអ្នកបានហើយ។",
                chat_ids=owners)
            return {"success": ok, "detail": f"Sent to {len(owners)} owner chat(s)" if ok
                    else "Failed: has the owner pressed Start in the bot? Is the chat id right?"}
        own = bool(config.FARM_TEAM_CHAT_IDS.get(farm))
        ok = telegram.send_farm(farm, f"✅ *Test — {name} team chat*\nAlerts for {name} will arrive here.")
        where = f"TELEGRAM_CHAT_{farm.upper()}" if own else "the shared team chat (no farm chat set)"
        return {"success": ok, "detail": f"Sent to {where}" if ok else "Failed — is the bot in that group?"}

    if not telegram.is_configured():
        return {
            "success": False,
            "detail":  "Telegram not configured. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in backend/.env",
        }
    if not telegram.has_shared_chat():
        return {
            "success": False,
            "detail":  "No shared chat (TELEGRAM_CHAT_ID) is set, so there is nowhere to send this. "
                       "Use the Team chat buttons to test each farm's topic.",
        }

    now = datetime.now(config.TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
    msg = (
        f"✅ *Greenhouse Monitor — Test Notification*\n"
        f"Your Telegram alerts are working correctly.\n"
        f"Time: {now}"
    )
    ok = telegram.send_message(msg)
    return {
        "success": ok,
        "detail":  "Message sent successfully" if ok else "Failed — check bot token and chat ID",
    }


@router.post("/check-now")
def trigger_check(_user: dict = Depends(auth_service.require_write_access)) -> dict:
    """Manually trigger an immediate alert check (useful for testing thresholds)."""
    try:
        alert_checker.run_all_checks()
        return {"success": True, "detail": "Check completed — see /history for any new alerts"}
    except Exception as exc:
        return {"success": False, "detail": str(exc)}


def _farm_filter(user: dict, farm: str | None) -> str | list[str] | None:
    """
    Resolve the effective farm filter for a log query: a specific farm (after
    checking access), or the caller's full allowed-farms list when no farm
    was requested (so an unscoped query never shows farms outside their
    access), or None if the caller is genuinely unrestricted.
    """
    if farm is not None:
        auth_service.require_farm_access(user, farm)
        return farm
    # Normalised, not raw: a farms field saved as a string would otherwise be
    # passed down as one here and filter by substring further along.
    return auth_service.allowed_farms(user)


@router.get("/log")
def get_log(
    farm:       str | None = Query(default=None),
    alert_type: str | None = Query(default=None, alias="type"),
    event:      str | None = Query(default=None),
    days:       int        = Query(default=7,  ge=1, le=365),
    limit:      int        = Query(default=500, ge=1, le=2000),
    severity:   str | None = Query(default=None, pattern="^(critical|warning)$"),
    hide_reminders: bool   = Query(default=False),
    user:       dict       = Depends(auth_service.require_auth),
) -> dict:
    """
    Persistent alert log from SQLite.
    Filter by farm, type and event (each comma-separated for several, e.g.
    type=pump_lockout,offline&event=alert,resolved), severity, and days back.
    """
    rows = alert_log.get_logs(
        farm_id    = _farm_filter(user, farm),
        alert_type = alert_type,
        event      = event,
        days       = days,
        limit      = limit,
        severity   = severity,
        hide_reminders = hide_reminders,
    )
    return {"logs": rows, "count": len(rows)}


@router.get("/log/severity-counts")
def get_severity_counts(
    farm: str | None = Query(default=None),
    days: int        = Query(default=7, ge=1, le=365),
    user: dict       = Depends(auth_service.require_auth),
) -> dict:
    """Rows per severity tab, repeat warning reminders excluded."""
    return alert_log.severity_counts(_farm_filter(user, farm), days)


@router.get("/log/export")
def export_log(
    farm:       str | None = Query(default=None),
    alert_type: str | None = Query(default=None, alias="type"),
    event:      str | None = Query(default=None),
    days:       int        = Query(default=7, ge=1, le=365),
    severity:   str | None = Query(default=None, pattern="^(critical|warning)$"),
    hide_reminders: bool   = Query(default=False),
    user:       dict       = Depends(auth_service.require_auth),
) -> Response:
    """
    Download the persistent alert log as CSV. Same filters as /log,
    but not paginated — returns every matching row for the period.
    """
    rows = alert_log.get_logs(
        farm_id    = _farm_filter(user, farm),
        alert_type = alert_type,
        event      = event,
        days       = days,
        limit      = 100_000,
        severity   = severity,
        hide_reminders = hide_reminders,
    )

    fields = [
        "created_at", "farm_id", "alert_type", "event",
        "sensor_value", "threshold", "duration_min", "gap_minutes", "message",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)

    stamp = datetime.now(config.TIMEZONE).strftime("%Y%m%d_%H%M%S")
    name_parts = ["alert_log", f"{days}d"]
    if alert_type:
        name_parts.append(alert_type.replace(",", "+"))
    if event:
        name_parts.append(event.replace(",", "+"))
    if severity:
        name_parts.append(severity)
    name_parts.append(stamp)
    filename = "_".join(name_parts) + ".csv"

    # UTF-8 BOM so Excel on Windows renders the °/emoji in `message` correctly
    # instead of misreading the file as the system codepage.
    csv_text = chr(0xFEFF) + buf.getvalue()

    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/log/summary")
def get_log_summary(
    farm: str | None = Query(default=None),
    days: int        = Query(default=30, ge=1, le=365),
    user: dict       = Depends(auth_service.require_auth),
) -> dict:
    """Aggregated alert counts and average durations for the alert log page."""
    resolved = _farm_filter(user, farm)
    farm_ids = [resolved] if isinstance(resolved, str) else resolved
    return alert_log.get_summary(days=days, farm_ids=farm_ids)


@router.get("/digest-preview")
def digest_preview(
    farm: str,
    user: dict = Depends(auth_service.require_auth),
) -> dict:
    """
    Yesterday's daily summary for one farm, exactly as Telegram would get it.
    Read-only: builds the text, sends nothing.
    """
    auth_service.require_farm_access(user, farm)
    if farm not in config.FARMS:
        raise HTTPException(status_code=400, detail=f"Unknown farm '{farm}'")
    day = daily_digest.yesterday()
    section = daily_digest.farm_section(farm, day) or "No data yesterday."
    return {"farm": farm, "day": day.isoformat(),
            "text": f"{daily_digest.header(day)}\n\n{section}"}


@router.get("/farmer-weekly-preview")
def farmer_weekly_preview(
    farm: str,
    user: dict = Depends(auth_service.require_auth),
) -> dict:
    """
    The Khmer weekly message the farm owner would get next Monday, for the 7
    days up to yesterday. Read-only: builds the text, sends nothing.
    """
    auth_service.require_farm_access(user, farm)
    if farm not in config.FARMS:
        raise HTTPException(status_code=400, detail=f"Unknown farm '{farm}'")
    return {
        "farm":            farm,
        "text":            farmer_weekly.build(farm),
        # What the owner gets the moment the system thinks the tank is empty.
        # Farms with pump protection get the "pump turned off" version.
        "check_tank_text": farmer_weekly.check_tank_message(
            farm, locked=farm in config.DRY_RUN_PROTECTION),
        "owner_chat_set":  bool(config.FARM_OWNER_CHAT_IDS.get(farm)),
        "will_send":       farmer_weekly.has_data(farm),
        "enabled":         config.FARMER_WEEKLY_ENABLED,
        "send_hour":       config.FARMER_WEEKLY_HOUR,
    }
