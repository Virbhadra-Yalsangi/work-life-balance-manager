import os
import time
from datetime import date, timedelta
from pathlib import Path
import requests
from dotenv import load_dotenv

import database
from database import load_goal_hours
from suggestions import merge_goals, weekly_balance

try:
    from ai_coach import parse_natural_language_activities
except ImportError:
    parse_natural_language_activities = None

load_dotenv(Path(__file__).resolve().parent / ".env")

CATEGORY_LOOKUP = {
    "work": "Work",
    "study": "Study",
    "sleep": "Sleep",
    "exercise": "Exercise",
    "family": "Family & Friends",
    "friends": "Family & Friends",
    "personal": "Personal Care",
    "care": "Personal Care",
    "commute": "Commute",
    "meals": "Meals",
    "leisure": "Leisure",
    "other": "Other",
}


def _api_url(token, method):
    return f"https://api.telegram.org/bot{token}/{method}"


def _send_msg(token, chat_id, text):
    requests.post(
        _api_url(token, "sendMessage"),
        json={"chat_id": chat_id, "text": text},
        timeout=10,
    )


def handle_callback(token, callback_query):
    cq_id = callback_query.get("id")
    data = callback_query.get("data", "")
    message = callback_query.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")

    if ":" not in data:
        return

    action, raw_id = data.split(":", 1)
    try:
        plan_id = int(raw_id)
    except ValueError:
        return

    if action == "plan_done":
        _, reply = database.update_planned_activity_status(plan_id, "Completed")
        status_banner = f"✅ Plan #{plan_id} marked Completed! ({reply})"
    elif action == "plan_fail":
        database.update_planned_activity_status(
            plan_id, "Failed", "Marked Missed via Telegram button."
        )
        status_banner = f"❌ Plan #{plan_id} marked Missed."
    else:
        return

    requests.post(
        _api_url(token, "answerCallbackQuery"),
        json={"callback_query_id": cq_id, "text": status_banner[:190]},
        timeout=10,
    )
    if chat_id and message_id:
        orig_text = message.get("text", "")
        requests.post(
            _api_url(token, "editMessageText"),
            json={
                "chat_id": chat_id,
                "message_id": message_id,
                "text": f"{orig_text}\n\n{status_banner}",
            },
            timeout=10,
        )


def handle_text_message(token, message):
    chat_id = (message.get("chat") or {}).get("id")
    allowed_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if allowed_chat and str(chat_id) != allowed_chat:
        return

    text = (message.get("text") or "").strip()
    if not text:
        return

    lower_text = text.lower()

    if lower_text.startswith("/start") or lower_text.startswith("/help"):
        _send_msg(
            token,
            chat_id,
            "👋 *Work-Life Balance Bot Commands:*\n"
            "• `/today` — Today's logged & remaining hours + streak\n"
            "• `/score` — 7-day Weekly Balance Score\n"
            "• `/log Work 2` — Quick log hours by category\n"
            "• Or send natural text like: `Studied 2 hours and 1 hour exercise`",
        )
        return

    if lower_text.startswith("/today"):
        today_d = date.today()
        logged = database.get_daily_total(today_d)
        rem = max(0.0, 24.0 - logged)
        streak = database.get_logging_streak(today_d)
        _send_msg(
            token,
            chat_id,
            f"📅 *Today ({today_d}):*\n"
            f"✅ Logged: *{logged:.2f}h*\n"
            f"⏳ Remaining in 24h: *{rem:.2f}h*\n"
            f"🔥 Logging Streak: *{streak} day(s)*",
        )
        return

    if lower_text.startswith("/score"):
        today_d = date.today()
        week_df = database.load_activities(today_d - timedelta(days=6), today_d)
        goals = merge_goals(load_goal_hours())
        res = weekly_balance(week_df, today_d, goals)
        score_str = "N/A" if res["score"] is None else f"{res['score']} / 100"
        _send_msg(
            token,
            chat_id,
            f"⚖️ *Weekly Balance Score:* *{score_str}*\n"
            f"📌 Status: *{res.get('label', '')}*\n"
            f"🗓️ Active days (last 7): *{res.get('active_days', 0)}*",
        )
        return

    if lower_text.startswith("/log"):
        parts = text.split()
        if len(parts) < 3:
            _send_msg(token, chat_id, "Usage: `/log Work 2` or `/log Exercise 0.75`")
            return
        cat_key = parts[1].lower()
        cat_name = CATEGORY_LOOKUP.get(cat_key)
        if not cat_name:
            _send_msg(
                token,
                chat_id,
                f"⚠️ Unknown category '{parts[1]}'. Try: Work, Study, Sleep, Exercise, Leisure, Meals, Personal Care.",
            )
            return
        try:
            hrs = float(parts[2])
        except ValueError:
            _send_msg(token, chat_id, "⚠️ Hours must be a number, e.g. `/log Work 2`")
            return

        note_txt = " ".join(parts[3:]).strip() or "Logged via Telegram /log"
        ok, msg = database.save_activity(date.today(), cat_name, hrs, note_txt)
        icon = "✅" if ok else "⚠️"
        _send_msg(token, chat_id, f"{icon} {cat_name} ({hrs:.2f}h) — {msg}")
        return

    if parse_natural_language_activities is None:
        _send_msg(
            token,
            chat_id,
            "ℹ️ Try `/today`, `/score`, `/log Work 2`, or tap ✅ / ❌ on reminders.",
        )
        return

    items, err = parse_natural_language_activities(text, date.today())
    if err or not items:
        _send_msg(token, chat_id, f"⚠️ Could not log: {err or 'No activities detected.'}")
        return

    lines = []
    for item in items:
        act_date = date.fromisoformat(item["activity_date"])
        ok, msg = database.save_activity(
            act_date,
            item["activity_type"],
            item["duration_hours"],
            item["notes"],
            item.get("energy_level", 3),
        )
        icon = "✅" if ok else "⚠️"
        lines.append(f"{icon} {item['activity_type']} ({item['duration_hours']}h) - {msg}")

    _send_msg(token, chat_id, "\n".join(lines))


def run_polling():
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("TELEGRAM_BOT_TOKEN missing in .env. Exiting.")
        return

    database.initialize_database()
    print("Two-way Telegram bot listening for commands, button taps & quick-logs... (Ctrl+C to stop)")
    offset = 0

    while True:
        try:
            resp = requests.get(
                _api_url(token, "getUpdates"),
                params={"timeout": 25, "offset": offset},
                timeout=35,
            ).json()
            for update in resp.get("result", []):
                offset = update["update_id"] + 1
                if "callback_query" in update:
                    handle_callback(token, update["callback_query"])
                elif "message" in update:
                    handle_text_message(token, update["message"])
        except KeyboardInterrupt:
            print("Stopped Telegram bot.")
            break
        except Exception as exc:
            print(f"Polling error: {exc}")
            time.sleep(5)


if __name__ == "__main__":
    run_polling()