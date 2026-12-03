import json
import shutil
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
import pandas as pd

DB_PATH = Path(__file__).resolve().parent / "data" / "work_life_balance.db"
BACKUP_DIR = Path(__file__).resolve().parent / "data" / "backups"

ALL_CHANNELS = ["telegram", "email"]

DEFAULT_TEMPLATES = [
    {"name": "Deep Work Block", "activity_type": "Work", "duration_hours": 2.0, "notes": "Focused execution"},
    {"name": "Study / Upskill", "activity_type": "Study", "duration_hours": 1.0, "notes": "Focused learning"},
    {"name": "Workout / Walk", "activity_type": "Exercise", "duration_hours": 0.75, "notes": "Movement session"},
    {"name": "Evening Wind-Down", "activity_type": "Personal Care", "duration_hours": 1.0, "notes": "Disconnect & recharge"},
]


def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS activities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            activity_date TEXT NOT NULL,
            activity_type TEXT NOT NULL,
            duration_hours REAL NOT NULL,
            energy_level INTEGER DEFAULT 3,
            notes TEXT,
            created_at TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS planned_activities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            activity_date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            activity_type TEXT NOT NULL,
            status TEXT DEFAULT 'Planned',
            notes TEXT,
            why_failed TEXT,
            created_at TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            planned_id INTEGER,
            channel TEXT NOT NULL,
            message TEXT NOT NULL,
            remind_at TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            failure_reason TEXT,
            updated_at TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_preferences (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    conn.commit()
    conn.close()


def initialize_database():
    return init_db()


def get_db_connection():
    return get_connection()


def get_enabled_channels(*args, **kwargs):
    return ["telegram", "email"]


# --- BACKUP & SAFETY HELPERS ---

def create_database_backup():
    if not DB_PATH.exists():
        return False, "Database file does not exist yet.", None
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_file = BACKUP_DIR / f"work_life_balance_backup_{stamp}.db"
        shutil.copy2(DB_PATH, backup_file)
        return True, f"Backup created: {backup_file.name}", str(backup_file)
    except Exception as e:
        return False, f"Backup failed: {e}", None


def get_database_backup_bytes():
    if not DB_PATH.exists():
        return None
    try:
        return DB_PATH.read_bytes()
    except Exception:
        return None


# --- ACTIVITY DATABASE FUNCTIONS ---

def load_activities(start_date, end_date):
    conn = get_connection()
    query = (
        "SELECT * FROM activities WHERE activity_date BETWEEN ? AND ? "
        "ORDER BY activity_date DESC, id DESC"
    )
    df = pd.read_sql_query(query, conn, params=(str(start_date), str(end_date)))
    conn.close()
    return df


def save_activity(activity_date, activity_type, duration_hours, notes="", energy_level=3, allow_over_24h=False):
    dur = float(duration_hours)
    if dur <= 0:
        return False, "Duration must be greater than 0 hours."
    if dur > 24.0 and not allow_over_24h:
        return False, "A single activity cannot exceed 24.0 hours."

    current_day_total = get_daily_total(activity_date)
    if not allow_over_24h and (current_day_total + dur) > 24.0 + 1e-9:
        available = max(0.0, 24.0 - current_day_total)
        return (
            False,
            f"Daily limit exceeded for {activity_date}: {current_day_total:.2f}h already logged "
            f"({available:.2f}h remaining within 24.00h).",
        )

    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    try:
        cursor.execute("""
            INSERT INTO activities (activity_date, activity_type, duration_hours, energy_level, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (str(activity_date), activity_type, dur, int(energy_level), notes, now))
        conn.commit()
        return True, "Activity saved successfully!"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def update_activity(record_id, activity_date, activity_type, duration_hours, notes="", allow_over_24h=False):
    dur = float(duration_hours)
    if dur <= 0:
        return False, "Duration must be greater than 0 hours."

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT COALESCE(SUM(duration_hours), 0.0) FROM activities WHERE activity_date = ? AND id != ?",
            (str(activity_date), int(record_id)),
        )
        other_hours = float(cursor.fetchone()[0] or 0.0)
        if not allow_over_24h and (other_hours + dur) > 24.0 + 1e-9:
            available = max(0.0, 24.0 - other_hours)
            return (
                False,
                f"Daily limit exceeded for {activity_date}: {other_hours:.2f}h logged in other entries "
                f"({available:.2f}h available).",
            )

        cursor.execute("""
            UPDATE activities
            SET activity_date = ?, activity_type = ?, duration_hours = ?, notes = ?
            WHERE id = ?
        """, (str(activity_date), activity_type, dur, notes, int(record_id)))
        conn.commit()
        return True, "Activity updated successfully!"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def delete_activity(record_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM activities WHERE id = ?", (int(record_id),))
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def get_daily_total(activity_date):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT SUM(duration_hours) FROM activities WHERE activity_date = ?",
        (str(activity_date),),
    )
    res = cursor.fetchone()[0]
    conn.close()
    return float(res) if res else 0.0


def get_logging_streak(reference_date=None):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT activity_date FROM activities ORDER BY activity_date DESC")
    rows = cursor.fetchall()
    conn.close()

    if not rows:
        return 0

    logged_dates = set()
    for r in rows:
        try:
            logged_dates.add(date.fromisoformat(str(r["activity_date"])))
        except ValueError:
            continue

    if not logged_dates:
        return 0

    anchor = reference_date if isinstance(reference_date, date) else date.today()
    if anchor in logged_dates:
        current = anchor
    elif (anchor - timedelta(days=1)) in logged_dates:
        current = anchor - timedelta(days=1)
    else:
        return 0

    streak = 0
    while current in logged_dates:
        streak += 1
        current -= timedelta(days=1)
    return streak


# --- PLANNED ACTIVITIES & REMINDERS ---

def load_planned_activities(start_date, end_date):
    conn = get_connection()
    query = (
        "SELECT id, activity_date, start_time, end_time, activity_type, status, notes, "
        "why_failed as activity_failure_reason FROM planned_activities "
        "WHERE activity_date BETWEEN ? AND ? ORDER BY activity_date ASC, start_time ASC"
    )
    df = pd.read_sql_query(query, conn, params=(str(start_date), str(end_date)))
    conn.close()
    return df


def save_planned_activity(activity_date, activity_type, start_time, end_time, notes=""):
    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    try:
        cursor.execute("""
            INSERT INTO planned_activities (activity_date, start_time, end_time, activity_type, status, notes, created_at)
            VALUES (?, ?, ?, ?, 'Planned', ?, ?)
        """, (str(activity_date), start_time, end_time, activity_type, notes, now))
        planned_id = cursor.lastrowid

        start_dt = datetime.strptime(f"{activity_date} {start_time}", "%Y-%m-%d %H:%M")
        remind_dt = start_dt - timedelta(minutes=5)
        remind_at_str = remind_dt.isoformat()

        clean_notes = notes if notes and str(notes).strip() else "No additional notes"
        msg = (
            f"🔔 *WORK-LIFE BALANCE REMINDER*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎯 *Activity:* {activity_type}\n"
            f"📅 *Date:* {activity_date}\n"
            f"⏰ *Starts at:* {start_time}\n"
            f"📝 *Notes:* {clean_notes}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💡 *Tip:* Stay focused, you've got this! Take short breaks when needed."
        )

        for ch in ALL_CHANNELS:
            cursor.execute("""
                INSERT INTO reminders (planned_id, channel, message, remind_at, status, updated_at)
                VALUES (?, ?, ?, ?, 'pending', ?)
            """, (planned_id, ch, msg, remind_at_str, now))

        conn.commit()
        return True, "Planned activity saved successfully!"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def update_planned_activity(planned_id, activity_date, activity_type, start_time, end_time, notes=""):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            UPDATE planned_activities
            SET activity_date = ?, activity_type = ?, start_time = ?, end_time = ?, notes = ?
            WHERE id = ?
        """, (str(activity_date), activity_type, start_time, end_time, notes, int(planned_id)))
        conn.commit()
        return True, "Planned activity updated!"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def update_planned_activity_status(planned_id, status, why_failed=None):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        if why_failed is not None:
            cursor.execute(
                "UPDATE planned_activities SET status = ?, why_failed = ? WHERE id = ?",
                (status, why_failed, int(planned_id)),
            )
        else:
            cursor.execute(
                "UPDATE planned_activities SET status = ? WHERE id = ?",
                (status, int(planned_id)),
            )

        if status == "Completed":
            cursor.execute(
                "SELECT activity_date, activity_type, start_time, end_time, notes "
                "FROM planned_activities WHERE id = ?",
                (int(planned_id),),
            )
            plan = cursor.fetchone()
            if plan:
                p_date, p_type, s_time, e_time, p_notes = (
                    plan["activity_date"],
                    plan["activity_type"],
                    plan["start_time"],
                    plan["end_time"],
                    plan["notes"],
                )
                t1 = datetime.strptime(s_time, "%H:%M")
                t2 = datetime.strptime(e_time, "%H:%M")
                dur = (t2 - t1).seconds / 3600.0
                if dur > 0:
                    cursor.execute(
                        "SELECT COALESCE(SUM(duration_hours), 0.0) FROM activities WHERE activity_date = ?",
                        (str(p_date),),
                    )
                    day_total = float(cursor.fetchone()[0] or 0.0)
                    remaining_cap = max(0.0, 24.0 - day_total)
                    log_dur = min(dur, remaining_cap)
                    if log_dur > 0:
                        note_suffix = "" if log_dur == dur else f" (capped from {dur:.2f}h to fit 24h daily limit)"
                        cursor.execute("""
                            INSERT INTO activities (activity_date, activity_type, duration_hours, notes, created_at)
                            VALUES (?, ?, ?, ?, ?)
                        """, (
                            p_date,
                            p_type,
                            log_dur,
                            f"Completed plan: {p_notes}{note_suffix}",
                            datetime.now().isoformat(),
                        ))

        conn.commit()
        return True, f"Status updated to {status}!"
    except Exception as e:
        return False, str(e)
    finally:
        conn.close()


def delete_planned_activity(planned_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM planned_activities WHERE id = ?", (int(planned_id),))
    cursor.execute("DELETE FROM reminders WHERE planned_id = ?", (int(planned_id),))
    conn.commit()
    deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def mark_overdue_activities_failed():
    conn = get_connection()
    cursor = conn.cursor()
    now = datetime.now()
    try:
        cursor.execute(
            "SELECT id, activity_date, start_time, end_time "
            "FROM planned_activities WHERE status = 'Planned'"
        )
        plans = cursor.fetchall()
        for p in plans:
            plan_end_dt = datetime.strptime(
                f"{p['activity_date']} {p['end_time']}", "%Y-%m-%d %H:%M"
            )
            if now > plan_end_dt:
                reason = (
                    f"Planned {p['start_time']} to {p['end_time']} on {p['activity_date']}. "
                    "End time passed and it was not marked Completed."
                )
                cursor.execute(
                    "UPDATE planned_activities SET status = 'Failed', why_failed = ? WHERE id = ?",
                    (reason, p["id"]),
                )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def load_reminder_history(start_date, end_date):
    conn = get_connection()
    cols = [
        "reminder_id",
        "activity_id",
        "activity_date",
        "start_time",
        "activity_type",
        "channel",
        "reminder_at",
        "reminder_status",
        "failure_reason",
    ]
    try:
        query = """
            SELECT r.id as reminder_id, r.planned_id as activity_id, p.activity_date, p.start_time, p.activity_type,
                   r.channel, r.remind_at as reminder_at, r.status as reminder_status, r.failure_reason
            FROM reminders r
            JOIN planned_activities p ON r.planned_id = p.id
            WHERE p.activity_date BETWEEN ? AND ?
        """
        df = pd.read_sql_query(query, conn, params=(str(start_date), str(end_date)))
        if df.empty or "reminder_at" not in df.columns:
            return pd.DataFrame(columns=cols)
        return df
    except Exception:
        return pd.DataFrame(columns=cols)
    finally:
        conn.close()


def load_goal_hours():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value FROM user_preferences WHERE key LIKE 'goal_%'")
    rows = cursor.fetchall()
    conn.close()
    return {row["key"].replace("goal_", ""): float(row["value"]) for row in rows}


def save_goal_hours(goals_dict):
    conn = get_connection()
    cursor = conn.cursor()
    for cat, val in goals_dict.items():
        cursor.execute(
            "INSERT OR REPLACE INTO user_preferences (key, value) VALUES (?, ?)",
            (f"goal_{cat}", str(val)),
        )
    conn.commit()
    conn.close()


def reset_goal_hours():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM user_preferences WHERE key LIKE 'goal_%'")
    conn.commit()
    conn.close()


def load_activity_templates():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM user_preferences WHERE key = 'activity_templates'")
    row = cursor.fetchone()
    conn.close()
    if row and row["value"]:
        try:
            parsed = json.loads(row["value"])
            if isinstance(parsed, list) and parsed:
                return parsed
        except Exception:
            pass
    return list(DEFAULT_TEMPLATES)


def save_activity_template(name, activity_type, duration_hours, notes=""):
    templates = load_activity_templates()
    clean_name = str(name).strip()
    if not clean_name:
        return False, "Template name is required."
    templates.append({
        "name": clean_name,
        "activity_type": activity_type,
        "duration_hours": float(duration_hours),
        "notes": str(notes).strip(),
    })
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO user_preferences (key, value) VALUES ('activity_templates', ?)",
        (json.dumps(templates),),
    )
    conn.commit()
    conn.close()
    return True, f"Template '{clean_name}' saved."


def save_daily_checkin(check_date, mood_status, note=""):
    payload = {"mood": mood_status, "note": str(note).strip()}
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO user_preferences (key, value) VALUES (?, ?)",
        (f"checkin_{check_date}", json.dumps(payload)),
    )
    conn.commit()
    conn.close()


def load_daily_checkin(check_date):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT value FROM user_preferences WHERE key = ?",
        (f"checkin_{check_date}",),
    )
    row = cursor.fetchone()
    conn.close()
    if row and row["value"]:
        try:
            return json.loads(row["value"])
        except Exception:
            pass
    return None