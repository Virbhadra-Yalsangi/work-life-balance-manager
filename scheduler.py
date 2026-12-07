import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

DB_PATH = Path(__file__).resolve().parent / "data" / "work_life_balance.db"
IST = ZoneInfo("Asia/Kolkata")


def get_conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_next_planned_task(conn, act_date: str, current_start: str, current_id: int) -> str:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT activity_type, start_time, end_time
        FROM planned_activities
        WHERE activity_date = ? AND status = 'Planned' AND id != ? AND start_time >= ?
        ORDER BY start_time ASC
        LIMIT 1
        """,
        (act_date, current_id, current_start),
    )
    nxt = cur.fetchone()
    if nxt:
        return f"⏭️ *Next Task Today:* {nxt['activity_type']} ({nxt['start_time']} – {nxt['end_time']})"
    return "🏁 *Next Task Today:* No more scheduled tasks after this block."


def send_telegram_with_buttons(plan_id: int, text: str):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False, "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID"

    keyboard = {
        "inline_keyboard": [
            [
                {"text": "✅ Complete & Log 24h", "callback_data": f"plan_done:{plan_id}"},
                {"text": "❌ Skip / Missed", "callback_data": f"plan_skip:{plan_id}"},
            ],
            [
                {"text": "🔄 Replace with Custom Activity", "callback_data": f"plan_swap:{plan_id}"},
            ],
        ]
    }
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "Markdown",
                "reply_markup": keyboard,
            },
            timeout=10,
        )
        if resp.status_code == 200:
            return True, "Sent"
        return False, f"HTTP {resp.status_code}: {resp.text[:120]}"
    except Exception as exc:
        return False, str(exc)


def process_5min_reminders():
    conn = get_conn()
    cur = conn.cursor()
    now_ist = datetime.now(IST).replace(tzinfo=None)

    cur.execute(
        """
        SELECT r.id AS rem_id, r.planned_id, r.channel, r.remind_at,
               p.activity_date, p.start_time, p.end_time, p.activity_type, p.notes, p.status AS plan_status
        FROM reminders r
        JOIN planned_activities p ON r.planned_id = p.id
        WHERE LOWER(COALESCE(r.status, 'pending')) = 'pending'
        """
    )
    rows = cur.fetchall()

    for r in rows:
        if r["plan_status"] != "Planned":
            cur.execute(
                "UPDATE reminders SET status = 'Cancelled', updated_at = ? WHERE id = ?",
                (now_ist.isoformat(), r["rem_id"]),
            )
            continue

        start_dt = datetime.strptime(f"{r['activity_date']} {r['start_time']}", "%Y-%m-%d %H:%M")
        trigger_dt = start_dt - timedelta(minutes=5)

        if now_ist >= trigger_dt:
            if (r["channel"] or "telegram").lower() != "telegram":
                cur.execute(
                    "UPDATE reminders SET status = 'Failed', failure_reason = ?, updated_at = ? WHERE id = ?",
                    ("Email SMTP not configured; handled via Telegram", now_ist.isoformat(), r["rem_id"]),
                )
                continue

            next_line = get_next_planned_task(conn, r["activity_date"], r["start_time"], r["planned_id"])
            clean_note = r["notes"] if r["notes"] and str(r["notes"]).strip() else "Focused block"
            msg = (
                f"⏰ *5-MINUTE HEADS UP!*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🎯 *Starting Soon:* {r['activity_type']}\n"
                f"🕒 *Slot:* {r['start_time']} – {r['end_time']} ({r['activity_date']})\n"
                f"📝 *Note:* {clean_note}\n"
                f"{next_line}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"👇 Choose what you want to do:"
            )
            ok, reason = send_telegram_with_buttons(r["planned_id"], msg)
            if ok:
                cur.execute(
                    "UPDATE reminders SET status = 'Sent', failure_reason = NULL, updated_at = ? WHERE id = ?",
                    (now_ist.isoformat(), r["rem_id"]),
                )
            else:
                cur.execute(
                    "UPDATE reminders SET status = 'Failed', failure_reason = ?, updated_at = ? WHERE id = ?",
                    (reason, now_ist.isoformat(), r["rem_id"]),
                )

    conn.commit()
    conn.close()


if __name__ == "__main__":
    print("🚀 5-Minute Reminder Scheduler running (IST)...")
    while True:
        try:
            process_5min_reminders()
        except Exception as e:
            print(f"[Scheduler Error] {e}")
        time.sleep(20)