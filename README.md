# ⚖️ Work-Life Balance Manager

> **Not just a stopwatch—a 24-hour life-balance engine with 5-minute pre-activity alerts, flexible Telegram task swapping, burnout & goal-pace analytics, and a dedicated AI Coach.**

[![Streamlit App](https://static.streamlit.io/badges/streamlit_badge_black_white.svg)](https://work-life-balance-manager-gfneyvtkaekyejbqcwkjr7.streamlit.app/)

---

## 🌟 What Makes This Different?

Most time trackers only count billable or work hours, and most habit apps only check off to-dos. **Work-Life Balance Manager** treats a **24-hour day as a connected system**—balancing productivity (`Work`, `Study`) with real recovery (`Sleep`, `Exercise`, `Personal Care`) while adapting when plans change mid-day.

* **⚡ Frictionless Daily Habit Loop:** *Smart Today Strip*, dynamic *Most Used First* quick-log buttons, *Yesterday Catch-Up* to protect streaks, and a *30-second Daily Wrap-Up*.
* **⏰ 5-Minute Pre-Activity Alerts + Next Task Highlight:** Get notified 5 minutes before a planned block begins, along with what comes next in your day and how many of your 24 hours remain free.
* **🔄 Flexible Mid-Day Swapping via Telegram:** Plans shift—reply with `<Activity> <Hours>` (e.g., `Study 1.5`) or `/log <Activity> <Hours>` to log what you actually did inside the 24-hour cap.
* **🩺 Burnout Risk, Recovery Index & Goal Pace:** Tracks workload strain, sleep rhythm, week-over-week shifts, and required daily pace to hit 7-day targets.
* **🤖 Dedicated AI Coach Chat:** Topic-aware coaching chat covering burnout, sleep, work focus, exercise, study pace, and remaining daily schedule.

---

## 🏗️ How It Works Together

```text
+-----------------------------------+        +------------------------+
|   Streamlit Web App (app.py)      | <----> |   SQLite Database      |
|   Overview · Balance · Planner    |        |   (Activities, Plans,  |
|   AI Coach · Analytics · Records  |        |    Reminders, Goals)   |
+-----------------------------------+        +------------------------+
                  ^                                      ^
                  |                                      |
                  v                                      v
+-----------------------------------+        +------------------------+
|   5-Min Scheduler (scheduler.py)  | -----> |  Telegram Two-Way Bot  |
|   Triggers T-5m alerts & highlights|        |  /today · /log · Swap  |
|   the next scheduled task         |        |  Updates 24h log live  |
+-----------------------------------+        +------------------------+

pip install -r requirements.txt

# Terminal 1: Web Dashboard
streamlit run app.py

# Terminal 2: 5-Minute Pre-Activity Reminder Scheduler
python scheduler.py

# Terminal 3: Two-Way Telegram Bot (for /today, /log & flexible swaps)
python telegram_bot.py