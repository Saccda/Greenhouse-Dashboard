"""
Telegram Bot notification service.

Uses only the `requests` library (already a dependency) — no Telegram SDK needed.
Configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env to enable.

How to get your credentials:
  1. Open Telegram → search for @BotFather → /newbot → follow prompts
  2. Copy the token BotFather gives you → TELEGRAM_BOT_TOKEN
  3. Send any message to your new bot, then visit:
     https://api.telegram.org/bot<TOKEN>/getUpdates
     and copy the "chat":{"id": ...} value → TELEGRAM_CHAT_ID
"""
from __future__ import annotations

import requests
import config

_API = "https://api.telegram.org/bot{token}/sendMessage"


def is_configured() -> bool:
    """
    A bot token and somewhere to send: the shared TELEGRAM_CHAT_ID, or at least
    one farm's own chat (TELEGRAM_CHAT_<FARM>). A setup with one topic per farm
    needs no shared chat, and must not read as "Not configured".
    """
    return bool(config.TELEGRAM_BOT_TOKEN and (
        config.TELEGRAM_CHAT_ID or any(config.FARM_TEAM_CHAT_IDS.values())))


def has_shared_chat() -> bool:
    return bool(config.TELEGRAM_BOT_TOKEN and _chat_ids())


def _chat_ids() -> list[str]:
    """
    Parse TELEGRAM_CHAT_ID into a list.
    Supports a single ID or comma-separated IDs, e.g.:
        644817923
        644817923,-1001234567890
    """
    raw = config.TELEGRAM_CHAT_ID
    return [cid.strip() for cid in raw.split(",") if cid.strip()]


def _target(chat: str) -> dict:
    """
    "CHAT_ID" or "CHAT_ID:TOPIC_ID" -> the sendMessage fields for it. The topic
    form posts into one topic of a group with Topics turned on, so each farm
    can have its own topic inside a single group (config.FARM_TEAM_CHAT_IDS).
    """
    chat_id, _, topic = chat.strip().partition(":")
    out: dict = {"chat_id": chat_id.strip()}
    if topic.strip():
        out["message_thread_id"] = int(topic)
    return out


def send_message(text: str, chat_ids: list[str] | None = None) -> bool:
    """
    Send a Markdown-formatted message to all configured chat IDs.
    Returns True if every send succeeded, False if any failed.

    chat_ids overrides the team chat, for messages meant for someone else
    (a farm owner). None means the team chat from TELEGRAM_CHAT_ID.
    """
    if chat_ids is None:
        if not has_shared_chat():
            print("[Telegram] No shared chat — set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
            return False
        chat_ids = _chat_ids()
    elif not config.TELEGRAM_BOT_TOKEN or not chat_ids:
        return False

    token    = config.TELEGRAM_BOT_TOKEN
    all_ok   = True

    for chat_id in chat_ids:
        try:
            # Inside the try: a mistyped topic in .env fails this chat only.
            payload = {"text": text, "parse_mode": "Markdown", **_target(chat_id)}
            resp = requests.post(_API.format(token=token), json=payload, timeout=10)
            if not resp.ok:
                print(f"[Telegram] Send to {chat_id} failed: {resp.status_code} — {resp.text[:200]}")
                all_ok = False
        except Exception as exc:
            print(f"[Telegram] Error sending to {chat_id}: {exc}")
            all_ok = False

    return all_ok


def send_farm(farm_id: str, text: str) -> bool:
    """
    Send a team message about one farm to that farm's own chat
    (TELEGRAM_CHAT_<FARM>), or to the shared team chat if it has none.
    """
    return send_message(text, chat_ids=config.FARM_TEAM_CHAT_IDS.get(farm_id) or None)
