import os
import time
from datetime import timedelta
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv

import database
from database import init_db, mark_overdue_activities_failed
from notifications import process_pending_reminders
from database import init_db, load_goal_hours, mark_overdue_activities_failed
from suggestions import merge_goals, weekly_balance

load_dotenv(Path(__file__).resolve().parent / ".env")

LAST_EVENING_REPORT_DATE = None


def _send_evening_summary_if_due():
    global LAST_EVENING_REPORT_DATE
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return

    now_ist = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    today_d = now_ist.date()

    # Send once per day at or after 21:00 IST
    if now_ist.hour < 21:
        return
    if LAST_EVENING_REPORT_DATE == str(today_d):
        return

    logged_today = database.get_daily_total(today_d)
    streak_days = database.get_logging_streak(today_d)
    plans_df = database.load_planned_activities(today_d, today_d)

    completed_cnt = int((plans_df["status"] == "Completed").sum()) if not plans_df.empty else 0
    failed_cnt = int((plans_df["status"] == "Failed").sum()) if not plans_df.empty else 0

    week_df = database.load_activities(today_d - timedelta(days=6), today_d)
    goals = merge_goals(load_goal_hours())
    bal = weekly_balance(week_df, today_d, goals)
    score_txt = "N/A" if bal["score"] is None else f"{bal['score']} / 100"

    msg = (
        f"🌙 *EVENING WORK-LIFE SUMMARY ({today_d})*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"✅ *Logged Today:* {logged_today:.2f}h\n"
        f"📋 *Plans:* {completed_cnt} Completed · {failed_cnt} Missed/Overdue\n"
        f"⚖️ *7-Day Balance Score:* {score_txt}\n"
        f"🔥 *Logging Streak:* {streak_days} day(s)\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💡 *Tomorrow Tip:* Set 1 priority block early and protect your wind-down time."
    )

    resp = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": msg},
        timeout=10,
    )
    if resp.ok:
        LAST_EVENING_REPORT_DATE = str(today_d)
        print(f"Evening summary report sent for {today_d}.")


def run_scheduler_job():
    try:
        init_db()
        mark_overdue_activities_failed()
        process_pending_reminders()
        _send_evening_summary_if_due()
        print("Scheduler heartbeat: Checked reminders, activities & evening summary successfully.")
    except Exception as e:
        print(f"Error in scheduler job: {e}")


def init_scheduler():
    scheduler = BackgroundScheduler()
    scheduler.add_job(run_scheduler_job, "interval", minutes=1)
    scheduler.start()


if __name__ == "__main__":
    init_db()
    init_scheduler()
    print("Local Background Scheduler started successfully...")
    try:
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        print("Scheduler stopped.")