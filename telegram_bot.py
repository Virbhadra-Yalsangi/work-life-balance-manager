import os
import sqlite3
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
DB_PATH = Path(__file__).resolve().parent / "data" / "work_life_balance.db"
IST = ZoneInfo("Asia/Kolkata")

PENDING_SWAP_PLAN = {}


def get_conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def tg_call(method: str, payload: dict):
    if not TOKEN:
        return None
    try:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}", json=payload, timeout=15)
        return r.json()
    except Exception:
        return None


def send_msg(chat_id: str, text: str, reply_markup=None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    tg_call("sendMessage", payload)


def get_day_total(conn, day_str: str) -> float:
    cur = conn.cursor()
    cur.execute("SELECT COALESCE(SUM(duration_hours), 0.0) FROM activities WHERE activity_date = ?", (day_str,))
    return float(cur.fetchone()[0] or 0.0)


def log_within_24h(conn, day_str: str, act_type: str, hrs: float, note: str):
    used = get_day_total(conn, day_str)
    rem = max(0.0, 24.0 - used)
    if rem <= 0:
        return False, f"⚠️ {day_str} already has 24.00h logged.", used
    actual_hrs = min(float(hrs), rem)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO activities (activity_date, activity_type, duration_hours, energy_level, notes, created_at)
        VALUES (?, ?, ?, 3, ?, ?)
        """,
        (day_str, act_type, actual_hrs, note, datetime.now(IST).isoformat()),
    )
    new_total = used + actual_hrs
    return True, f"✅ Logged *{actual_hrs:.2f}h {act_type}* for {day_str}. Today: *{new_total:.2f}/24.00h*", new_total


def complete_plan_and_log(plan_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM planned_activities WHERE id = ?", (plan_id,))
    plan = cur.fetchone()
    if not plan:
        conn.close()
        return f"Plan #{plan_id} not found."

    t1 = datetime.strptime(plan["start_time"], "%H:%M")
    t2 = datetime.strptime(plan["end_time"], "%H:%M")
    dur = max(0.25, (t2 - t1).seconds / 3600.0)

    cur.execute("UPDATE planned_activities SET status = 'Completed' WHERE id = ?", (plan_id,))
    ok, msg, _ = log_within_24h(
        conn,
        plan["activity_date"],
        plan["activity_type"],
        dur,
        f"Telegram completed plan #{plan_id}: {plan['notes'] or ''}".strip(),
    )
    conn.commit()
    conn.close()
    return msg if ok else f"Plan marked Completed, {msg}"


def skip_plan(plan_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE planned_activities SET status = 'Failed', why_failed = ? WHERE id = ?",
        ("Skipped by user via Telegram alert", plan_id),
    )
    conn.commit()
    conn.close()
    return f"❌ Plan #{plan_id} marked as Skipped/Missed."


def replace_plan_with_custom(plan_id: int, new_act: str, new_hrs: float):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM planned_activities WHERE id = ?", (plan_id,))
    plan = cur.fetchone()
    day_str = plan["activity_date"] if plan else date.today().isoformat()

    if plan:
        cur.execute(
            "UPDATE planned_activities SET status = 'Completed', activity_type = ?, notes = ? WHERE id = ?",
            (new_act, f"Swapped via Telegram ({new_hrs:.2f}h)", plan_id),
        )
    ok, msg, _ = log_within_24h(
        conn,
        day_str,
        new_act,
        new_hrs,
        f"Flexible swap on Telegram (plan #{plan_id})",
    )
    conn.commit()
    conn.close()
    return msg


def handle_callback(cb: dict):
    cb_id = cb["id"]
    chat_id = str(cb["message"]["chat"]["id"])
    data = cb.get("data", "")
    tg_call("answerCallbackQuery", {"callback_query_id": cb_id})

    if data.startswith("plan_done:"):
        pid = int(data.split(":")[1])
        reply = complete_plan_and_log(pid)
        send_msg(chat_id, reply)
    elif data.startswith("plan_skip:"):
        pid = int(data.split(":")[1])
        reply = skip_plan(pid)
        send_msg(chat_id, reply)
    elif data.startswith("plan_swap:"):
        pid = int(data.split(":")[1])
        PENDING_SWAP_PLAN[chat_id] = pid
        send_msg(
            chat_id,
            f"🔄 *Flexible Activity Swap for Plan #{pid}*\n"
            "Send your needed activity and duration in hours, for example:\n"
            "• `Study 1.5`\n"
            "• `Exercise 0.75`\n"
            "• `Personal Care 1`",
        )


def handle_text(chat_id: str, text: str):
    clean = text.strip()
    if chat_id in PENDING_SWAP_PLAN and not clean.startswith("/"):
        pid = PENDING_SWAP_PLAN.pop(chat_id)
        parts = clean.rsplit(" ", 1)
        if len(parts) == 2:
            try:
                hrs = float(parts[1])
                act_name = parts[0].strip().title()
                reply = replace_plan_with_custom(pid, act_name, hrs)
                send_msg(chat_id, f"🔄 *Plan #{pid} Replaced!*\n{reply}")
                return
            except ValueError:
                pass
        send_msg(chat_id, "⚠️ Please send format like `Study 1.5` or `Exercise 0.75`.")
        return

    if clean.startswith("/today"):
        conn = get_conn()
        day_s = date.today().isoformat()
        used = get_day_total(conn, day_s)
        cur = conn.cursor()
        cur.execute(
            "SELECT activity_type, duration_hours FROM activities WHERE activity_date = ? ORDER BY id DESC",
            (day_s,),
        )
        items = cur.fetchall()
        conn.close()
        lines = [f"📊 *Today ({day_s}): {used:.2f} / 24.00h*"]
        for it in items:
            lines.append(f"• {it['activity_type']}: {it['duration_hours']:.2f}h")
        send_msg(chat_id, "\n".join(lines))
    elif clean.startswith("/log "):
        parts = clean[5:].strip().rsplit(" ", 1)
        if len(parts) == 2:
            try:
                hrs = float(parts[1])
                act = parts[0].strip().title()
                conn = get_conn()
                _, msg, _ = log_within_24h(conn, date.today().isoformat(), act, hrs, "Logged via Telegram")
                conn.commit()
                conn.close()
                send_msg(chat_id, msg)
                return
            except ValueError:
                pass
        send_msg(chat_id, "Usage: `/log Study 1.5`")
    else:
        send_msg(
            chat_id,
            "👋 *Work-Life Balance Bot Ready!*\n"
            "• `/today` — Check today's 24h progress\n"
            "• `/log Work 2` — Quick log hours into 24h day\n"
            "• Tap buttons on any 5-min alert to Complete, Skip, or Swap with a custom activity!",
        )


def run_bot():
    print("🤖 Telegram Flexible Bot listening...")
    offset = None
    while True:
        res = tg_call("getUpdates", {"timeout": 25, "offset": offset})
        if res and res.get("ok"):
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                if "callback_query" in upd:
                    handle_callback(upd["callback_query"])
                elif "message" in upd and "text" in upd["message"]:
                    handle_text(str(upd["message"]["chat"]["id"]), upd["message"]["text"])
        time.sleep(1)


if __name__ == "__main__":
    run_bot()