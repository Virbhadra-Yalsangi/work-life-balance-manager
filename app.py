from database import (
    DB_PATH,
    initialize_database,
    get_daily_total,
    get_logging_streak,
    get_database_backup_bytes,
    log_day_pack,
    seed_sample_demo_data,
    load_activities,
    save_activity,
    update_activity,
    delete_activity,
    save_planned_activity,
    load_planned_activities,
    update_planned_activity,
    update_planned_activity_status,
    delete_planned_activity,
    load_reminder_history,
    mark_overdue_activities_failed,
    load_goal_hours,
    save_goal_hours,
    reset_goal_hours,
    load_activity_templates,
    save_activity_template,
    save_daily_checkin,
    load_daily_checkin,
    get_connection,
)
from suggestions import (
    WEEKLY_TARGETS,
    merge_goals,
    validate_goals,
    weekly_balance,
    planned_windows_today,
    pending_planned_hours,
    remaining_today,
    suggest_activities,
)
from insights import compute_burnout_and_recovery, compute_goal_pace

import os
import random
import sqlite3
import time
from pathlib import Path
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")


# =========================================================
# 1. CONFIGURATION AND DATABASE PATH
# =========================================================

ACTIVITIES = [
    "Work",
    "Study",
    "Sleep",
    "Exercise",
    "Family & Friends",
    "Personal Care",
    "Commute",
    "Meals",
    "Leisure",
    "Other",
]

PANEL_OPTIONS = [
    ("overview", "Overview"),
    ("balance", "Balance"),
    ("planner", "Planner"),
    ("coach", "AI Coach"),
    ("analytics", "Analytics"),
    ("records", "Records"),
]

MOTIVATIONAL_QUOTES = [
    "Small steady steps every single day beat heavy bursts once in a while.",
    "Protecting your sleep and recovery is part of doing great work—not a detour.",
    "You do not need a perfect 24 hours; you just need a thoughtful next hour.",
    "Consistency builds momentum—even a 30-minute focus block moves the needle.",
    "Balance is not doing everything at once; it is giving the right attention to what matters now.",
]

st.set_page_config(
    page_title="Work-Life Balance Manager",
    page_icon="⚖️",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _pick_motivational_message(context_kind="general"):
    if context_kind == "start":
        pool = [
            "You've got this! One focused block at a time brings big calm clarity.",
            "Show up for this block—distractions can wait until your break.",
            "Every strong routine starts with starting right now. Let's make this count!",
        ]
    elif context_kind == "finish":
        pool = [
            "Well done! Logging your progress keeps your momentum real and visible.",
            "Another block completed—your future self will thank you for this consistency.",
            "Great job staying on track today. Remember to breathe and recharge!",
        ]
    else:
        pool = MOTIVATIONAL_QUOTES
    return random.choice(pool)


def _send_telegram_alert(text):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False, "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID"
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
            timeout=8,
        )
        if resp.status_code == 200:
            return True, "Sent"
        return False, f"Telegram API HTTP {resp.status_code}: {resp.text[:120]}"
    except Exception as exc:
        return False, str(exc)


def _notify_session_event(event_kind, target_date, act_type, hrs, note=""):
    today_now = date.today()
    day_total = get_daily_total(today_now)
    streak_now = get_logging_streak(today_now)
    quote = _pick_motivational_message(event_kind)

    if event_kind == "start":
        header = "🚀 *Session Started*"
        ui_msg = (
            f"🚀 **Session Started:** **{float(hrs):.2f}h {act_type}** ({target_date}) · "
            f"Today: **{day_total:.2f}/24h** · Streak: **{streak_now}d**\n"
            f"💬 *Motivation:* {quote}"
        )
    else:
        header = "✅ *Session Logged & Completed*"
        ui_msg = (
            f"✅ **Logged {float(hrs):.2f}h {act_type}** ({target_date}) · "
            f"Today: **{day_total:.2f}/24h** · Streak: **{streak_now}d**\n"
            f"💬 *Motivation:* {quote}"
        )

    clean_note = note.strip() if note and str(note).strip() else "Standard session"
    tg_text = (
        f"{header}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 *Activity:* {act_type}\n"
        f"📅 *Date:* {target_date}\n"
        f"⏱️ *Duration:* {float(hrs):.2f} hrs\n"
        f"📝 *Note:* {clean_note}\n"
        f"📊 *Today Total:* {day_total:.2f} / 24.00 hrs · 🔥 *Streak:* {streak_now}d\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"✨ _{quote}_"
    )
    ok_tg, tg_reason = _send_telegram_alert(tg_text)
    if ok_tg:
        ui_msg += " · 📲 *Telegram notified*"
    else:
        ui_msg += f" · ⚠️ *Notification note:* {tg_reason}"

    st.session_state["action_banner"] = ("success", ui_msg)


def _log_with_feedback(target_date, act_type, hrs, note, event_kind="finish"):
    saved, message = save_activity(target_date, act_type, float(hrs), note)
    if saved:
        _notify_session_event(event_kind, target_date, act_type, hrs, note)
    else:
        st.session_state["action_banner"] = ("warning", message)
    return saved, message


def _process_due_reminders_now():
    conn = get_connection()
    cursor = conn.cursor()
    now_ist = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    sent_count = 0
    failed_count = 0
    due_count = 0
    try:
        cursor.execute("PRAGMA table_info(reminders)")
        rem_cols = {r["name"] for r in cursor.fetchall()}

        time_col = None
        for cand in ("remind_at", "reminder_at", "scheduled_for", "notify_at"):
            if cand in rem_cols:
                time_col = cand
                break

        status_col = "status" if "status" in rem_cols else ("reminder_status" if "reminder_status" in rem_cols else None)
        plan_fk = None
        for fk_cand in ("planned_id", "activity_id", "plan_id"):
            if fk_cand in rem_cols:
                plan_fk = fk_cand
                break

        if not status_col:
            return 0, 0, 0

        if plan_fk:
            cursor.execute(
                f"SELECT r.id, r.{plan_fk} AS pid, r.channel, "
                f"{'r.' + time_col if time_col else 'NULL'} AS r_time, "
                f"p.activity_date, p.start_time, p.end_time, p.activity_type, p.notes, p.status AS plan_status "
                f"FROM reminders r LEFT JOIN planned_activities p ON r.{plan_fk} = p.id "
                f"WHERE LOWER(COALESCE(r.{status_col}, 'pending')) = 'pending'"
            )
        else:
            cursor.execute(
                f"SELECT r.id, NULL AS pid, r.channel, "
                f"{'r.' + time_col if time_col else 'NULL'} AS r_time, "
                f"NULL AS activity_date, NULL AS start_time, NULL AS end_time, "
                f"NULL AS activity_type, NULL AS notes, 'Planned' AS plan_status "
                f"FROM reminders r WHERE LOWER(COALESCE(r.{status_col}, 'pending')) = 'pending'"
            )

        due_rows = cursor.fetchall()
        for row in due_rows:
            if row["plan_status"] and row["plan_status"] != "Planned":
                continue

            is_due = True
            if row["activity_date"] and row["start_time"]:
                try:
                    start_dt = datetime.strptime(f"{row['activity_date']} {row['start_time']}", "%Y-%m-%d %H:%M")
                    is_due = now_ist >= (start_dt - timedelta(minutes=5))
                except Exception:
                    is_due = True
            elif row["r_time"]:
                try:
                    r_dt = datetime.fromisoformat(str(row["r_time"])[:19])
                    is_due = now_ist >= r_dt
                except Exception:
                    is_due = True

            if not is_due:
                continue

            due_count += 1
            rem_id = row["id"]
            channel = (row["channel"] or "telegram").lower()
            act_date_str = str(row["activity_date"] or now_ist.date().isoformat())
            day_used = get_daily_total(date.fromisoformat(act_date_str[:10])) if len(act_date_str) >= 10 else get_daily_total(now_ist.date())
            rem_24h = max(0.0, 24.0 - day_used)

            dur_txt = ""
            slot_txt = ""
            if row["start_time"] and row["end_time"]:
                try:
                    t1 = datetime.strptime(str(row["start_time"])[:5], "%H:%M")
                    t2 = datetime.strptime(str(row["end_time"])[:5], "%H:%M")
                    dur_hrs = max(0.25, round((t2 - t1).total_seconds() / 3600.0, 2))
                    dur_txt = f"⏱️ *Duration:* {dur_hrs:.2f} hrs\n"
                    slot_txt = f"🕒 *Time Window:* {row['start_time']} – {row['end_time']}\n"
                except Exception:
                    slot_txt = f"🕒 *Start Time:* {row['start_time']}\n"

            next_txt = ""
            if row["pid"] and row["start_time"]:
                cursor.execute(
                    "SELECT activity_type, start_time, end_time FROM planned_activities "
                    "WHERE activity_date = ? AND status = 'Planned' AND id != ? AND start_time >= ? "
                    "ORDER BY start_time ASC LIMIT 1",
                    (row["activity_date"], row["pid"], row["start_time"]),
                )
                nxt = cursor.fetchone()
                if nxt:
                    next_txt = f"⏭️ *Next Task:* {nxt['activity_type']} ({nxt['start_time']}–{nxt['end_time']})\n"

            msg = (
                f"⏰ *5-MINUTE ACTIVITY ALERT!*\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🎯 *Activity:* {row['activity_type'] or 'Scheduled Activity'}\n"
                f"📅 *Date:* {act_date_str} · 🕒 *Alert Time:* {now_ist:%H:%M} IST\n"
                f"{slot_txt}{dur_txt}{next_txt}"
                f"🔋 *24h Remaining Today:* {rem_24h:.2f} hrs available to schedule/log\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🔄 Want to change or swap? Reply `<Activity> <Hours>` (e.g. `Study 1.5`) or `/log <Activity> <Hours>`!"
            )

            if channel == "telegram":
                ok, reason = _send_telegram_alert(msg)
                if ok:
                    params = ["Sent"]
                    if "failure_reason" in rem_cols:
                        params.append(None)
                    if "updated_at" in rem_cols:
                        params.append(now_ist.isoformat())
                    params.append(rem_id)
                    set_clause = f"{status_col} = ?" + (", failure_reason = ?" if "failure_reason" in rem_cols else "") + (", updated_at = ?" if "updated_at" in rem_cols else "")
                    cursor.execute(f"UPDATE reminders SET {set_clause} WHERE id = ?", params)
                    sent_count += 1
                else:
                    params = ["Failed"]
                    if "failure_reason" in rem_cols:
                        params.append(reason)
                    if "updated_at" in rem_cols:
                        params.append(now_ist.isoformat())
                    params.append(rem_id)
                    set_clause = f"{status_col} = ?" + (", failure_reason = ?" if "failure_reason" in rem_cols else "") + (", updated_at = ?" if "updated_at" in rem_cols else "")
                    cursor.execute(f"UPDATE reminders SET {set_clause} WHERE id = ?", params)
                    failed_count += 1
            else:
                reason = "Email SMTP not configured"
                params = ["Failed"]
                if "failure_reason" in rem_cols:
                    params.append(reason)
                if "updated_at" in rem_cols:
                    params.append(now_ist.isoformat())
                params.append(rem_id)
                set_clause = f"{status_col} = ?" + (", failure_reason = ?" if "failure_reason" in rem_cols else "") + (", updated_at = ?" if "updated_at" in rem_cols else "")
                cursor.execute(f"UPDATE reminders SET {set_clause} WHERE id = ?", params)
                failed_count += 1

        conn.commit()
    finally:
        conn.close()
    return due_count, sent_count, failed_count


# =========================================================
# 2. PROFESSIONAL RESPONSIVE DESIGN AND CHARTS
# =========================================================

try:
    st.markdown(
        f"<style>{Path(__file__).with_name('styles.css').read_text(encoding='utf-8')}</style>",
        unsafe_allow_html=True,
    )
except OSError:
    pass

CHART_COLORS = [
    "#2DD4BF", "#818CF8", "#F59E0B", "#F472B6", "#34D399",
    "#60A5FA", "#FB7185", "#A78BFA", "#FBBF24", "#22D3EE",
]
px.defaults.color_discrete_sequence = CHART_COLORS
_streamlit_plotly_chart = st.plotly_chart


def _styled_plotly_chart(figure, *args, **kwargs):
    figure.update_layout(
        colorway=CHART_COLORS,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#E2E8F0"),
        legend=dict(bgcolor="rgba(0,0,0,0)"),
    )
    kwargs.setdefault("theme", None)
    return _streamlit_plotly_chart(figure, *args, **kwargs)


st.plotly_chart = _styled_plotly_chart


# =========================================================
# 3. INITIALIZE DATABASE
# =========================================================

try:
    initialize_database()
except sqlite3.Error as error:
    st.error(f"Database initialization failed: {error}")
    st.stop()


# =========================================================
# 4. HEADER & SINGLE CLEAN NAVIGATION SWITCHER
# =========================================================

st.session_state.setdefault("panel", "overview")
panel_keys = [k for k, _ in PANEL_OPTIONS]
panel_labels = {k: lbl for k, lbl in PANEL_OPTIONS}

st.title("⚖️ Work-Life Balance Manager")
st.caption("Daily habit loop, 1-click activity logging, dedicated AI Coach chat, and smart reminders.")

banner_msg = st.session_state.pop("action_banner", None)
if banner_msg:
    (st.success if banner_msg[0] == "success" else st.warning)(banner_msg[1])

chosen_panel_label = st.radio(
    "Navigation",
    options=[panel_labels[k] for k in panel_keys],
    index=panel_keys.index(st.session_state["panel"]) if st.session_state["panel"] in panel_keys else 0,
    horizontal=True,
    label_visibility="collapsed",
    key="clean_nav_radio",
)
label_to_key = {v: k for k, v in panel_labels.items()}
st.session_state["panel"] = label_to_key.get(chosen_panel_label, "overview")

with st.expander("ℹ️ App & Database Info", expanded=False):
    st.write("Application: Work-Life Balance Manager")
    st.write("Database: SQLite | Charts: Plotly | Interface: Streamlit")
    st.code(str(DB_PATH))


# =========================================================
# 5. SIDEBAR: QUICK PRESETS, DAY PACK, TEMPLATES, FORM & DEMO DATA
# =========================================================

today = date.today()
yesterday = today - timedelta(days=1)
today_logged_now = get_daily_total(today)

st.sidebar.title("➕ Add an activity")
st.sidebar.caption(f"Today logged: **{today_logged_now:.2f}h** / 24.00h")

st.sidebar.markdown("**⚡ Quick Presets (1-Click Save):**")
preset_col1, preset_col2, preset_col3 = st.sidebar.columns(3)

with preset_col1:
    if st.button("⏱️ Work", use_container_width=True, help="Quick save 7h Work"):
        try:
            saved, _ = _log_with_feedback(today, "Work", 7.0, "Quick preset work", event_kind="finish")
            if saved:
                st.rerun()
        except Exception as e:
            st.sidebar.error(str(e))

with preset_col2:
    if st.button("🏃 Exer", use_container_width=True, help="Quick save 45m Exercise"):
        try:
            saved, _ = _log_with_feedback(today, "Exercise", 0.75, "Quick preset exercise", event_kind="finish")
            if saved:
                st.rerun()
        except Exception as e:
            st.sidebar.error(str(e))

with preset_col3:
    if st.button("💤 Sleep", use_container_width=True, help="Quick save 7h Sleep"):
        try:
            saved, _ = _log_with_feedback(today, "Sleep", 7.0, "Quick preset sleep", event_kind="finish")
            if saved:
                st.rerun()
        except Exception as e:
            st.sidebar.error(str(e))

with st.sidebar.expander("📦 1-Click Day Pack", expanded=False):
    pack_choice = st.selectbox(
        "Choose bundle",
        ["Balanced Day", "Study / Project Sprint"],
        key="day_pack_choice",
    )
    if st.button("⚡ Apply Day Pack Today", use_container_width=True, key="apply_day_pack_btn"):
        ok_p, msg_p = log_day_pack(today, pack_choice)
        if ok_p:
            st.session_state["action_banner"] = (
                "success",
                f"{msg_p} · Today: **{get_daily_total(today):.2f} / 24h** · "
                f"💬 {_pick_motivational_message('finish')}",
            )
            st.rerun()
        else:
            st.sidebar.warning(msg_p)

st.sidebar.markdown("---")

templates = load_activity_templates()
template_labels = [
    f"{t['name']} ({t['duration_hours']}h · {t['activity_type']})" for t in templates
]

with st.sidebar.expander("📌 Routine Templates & Catch-Up", expanded=False):
    catchup_choice = st.radio(
        "Log for",
        ["Today", "Yesterday"],
        horizontal=True,
        key="catchup_day_choice",
    )
    target_log_date = yesterday if catchup_choice == "Yesterday" else today

    selected_tpl_idx = st.selectbox(
        "Choose template",
        options=range(len(templates)),
        format_func=lambda idx: template_labels[idx],
        key="selected_routine_template",
    )
    chosen_tpl = templates[selected_tpl_idx]

    if st.button(f"⚡ Log to {catchup_choice}", use_container_width=True, key="apply_template_btn"):
        saved, message = _log_with_feedback(
            target_log_date,
            chosen_tpl["activity_type"],
            float(chosen_tpl["duration_hours"]),
            chosen_tpl.get("notes") or chosen_tpl["name"],
            event_kind="finish",
        )
        if saved:
            st.rerun()
        else:
            st.sidebar.error(message)

    with st.form("new_template_form", clear_on_submit=True):
        tpl_name = st.text_input("New template name", max_chars=40)
        tpl_type = st.selectbox("Activity", ACTIVITIES, key="new_tpl_type")
        tpl_hrs = st.number_input(
            "Hours", min_value=0.25, max_value=12.0, value=1.0, step=0.25, key="new_tpl_hrs"
        )
        tpl_notes = st.text_input("Default note", max_chars=120, key="new_tpl_notes")
        if st.form_submit_button("➕ Save template", use_container_width=True):
            ok, msg = save_activity_template(tpl_name, tpl_type, tpl_hrs, tpl_notes)
            if ok:
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)

with st.sidebar.form("add_activity_form", clear_on_submit=True):
    activity_date = st.date_input("Activity date", value=today)
    activity_type = st.selectbox("Activity", ACTIVITIES)
    duration = st.number_input("Duration (hours)", min_value=0.25, max_value=24.0, value=1.0, step=0.25)
    notes = st.text_input("Notes (optional)", max_chars=200)
    save_clicked = st.form_submit_button("💾 Save & Finish Activity", use_container_width=True)

if save_clicked:
    try:
        saved, message = _log_with_feedback(
            activity_date, activity_type, float(duration), notes, event_kind="finish"
        )
        if saved:
            st.rerun()
        else:
            st.sidebar.error(message)
    except (sqlite3.Error, ValueError) as error:
        st.sidebar.error(f"Could not save activity: {error}")

with st.sidebar.expander("🧪 Demo Data Helper", expanded=False):
    st.caption("Safely backs up SQLite first, then fills empty days across the last 14 days.")
    if st.button("🎲 Load Sample Demo Data", use_container_width=True, key="seed_demo_btn"):
        ok_s, msg_s = seed_sample_demo_data(today)
        if ok_s:
            st.session_state["action_banner"] = ("success", msg_s)
            st.rerun()
        else:
            st.sidebar.error(msg_s)


# =========================================================
# 6. DATE RANGE & KEY METRICS
# =========================================================

with st.expander("🗓️ Date Filter", expanded=False):
    filter_col1, filter_col2 = st.columns(2)
    with filter_col1:
        start_date = st.date_input("From", value=today - timedelta(days=6), key="filter_start")
    with filter_col2:
        end_date = st.date_input("To", value=today, key="filter_end")

if "filter_start" not in st.session_state:
    start_date = today - timedelta(days=6)
if "filter_end" not in st.session_state:
    end_date = today

if start_date > end_date:
    st.error("The start date cannot be later than the end date.")
    st.stop()

try:
    df = load_activities(start_date, end_date)
except (sqlite3.Error, pd.errors.DatabaseError) as error:
    st.error(f"Could not load activity records: {error}")
    st.stop()

total_hours = float(df["duration_hours"].sum()) if not df.empty else 0.0
work_hours = float(df.loc[df["activity_type"] == "Work", "duration_hours"].sum()) if not df.empty else 0.0
sleep_hours = float(df.loc[df["activity_type"] == "Sleep", "duration_hours"].sum()) if not df.empty else 0.0
active_days = int(df["activity_date"].nunique()) if not df.empty else 0
average_per_day = total_hours / active_days if active_days else 0.0
streak_days = get_logging_streak(today)

try:
    card_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    card_week = weekly_balance(
        load_activities(card_now.date() - timedelta(days=6), card_now.date()),
        card_now.date(),
        merge_goals(load_goal_hours()),
    )
    card_plans = load_planned_activities(today, today + timedelta(days=30))
    upcoming_plans = int((card_plans["status"] == "Planned").sum()) if not card_plans.empty else 0
except (sqlite3.Error, pd.errors.DatabaseError):
    card_week, upcoming_plans = {"score": None, "label": ""}, 0

m1, m2, m3, m4 = st.columns(4)
m1.metric("Today Logged", f"{today_logged_now:.1f} / 24h")
m2.metric("Streak", f"{streak_days}d")
m3.metric("Balance Score", "—" if card_week["score"] is None else f"{card_week['score']}/100")
m4.metric("Upcoming Plans", f"{upcoming_plans}")


# =========================================================
# 7. OVERVIEW PANEL
# =========================================================

if st.session_state["panel"] == "overview":
    today_hours = get_daily_total(today)
    yesterday_hours = get_daily_total(yesterday)
    remaining_hours = max(0.0, 24.0 - today_hours)

    strip_col1, strip_col2 = st.columns([3, 1])
    with strip_col1:
        if today_hours == 0.0:
            st.info(
                "🌅 **Smart Today Strip:** Nothing logged today yet. Start in 5 seconds with a **Balanced Day** pack or log your top activity below!"
            )
            smart_cta = ("📦 Apply Balanced Day", "pack")
        elif work_hours / max(active_days, 1) >= 8.0:
            st.warning(
                "⚡ **Smart Today Strip:** Work hours are running high. Take a break and log **45m Exercise** or **1h Personal Care** to protect your recovery."
            )
            smart_cta = ("🏃 Log +45m Exercise", "exer")
        elif remaining_hours >= 7.0:
            st.info(
                f"✨ **Smart Today Strip:** You have **{remaining_hours:.1f}h** unlogged today. Keep your **{streak_days}d streak** strong!"
            )
            smart_cta = ("💤 Log +7h Sleep", "sleep")
        else:
            st.success(
                f"🎯 **Smart Today Strip:** Great rhythm! **{today_hours:.1f}h** logged today with a **{streak_days}d streak**."
            )
            smart_cta = ("📚 Log +1h Study", "study")

    with strip_col2:
        if st.button(smart_cta[0], key="smart_strip_cta", use_container_width=True, type="primary"):
            if smart_cta[1] == "pack":
                ok_p, msg_p = log_day_pack(today, "Balanced Day")
                if ok_p:
                    st.session_state["action_banner"] = (
                        "success",
                        f"{msg_p} · 💬 {_pick_motivational_message('finish')}",
                    )
                    st.rerun()
            elif smart_cta[1] == "exer":
                ok_x, _ = _log_with_feedback(today, "Exercise", 0.75, "Smart strip recovery exercise", event_kind="finish")
                if ok_x:
                    st.rerun()
            elif smart_cta[1] == "sleep":
                ok_s, _ = _log_with_feedback(today, "Sleep", 7.0, "Smart strip sleep", event_kind="finish")
                if ok_s:
                    st.rerun()
            else:
                ok_st, _ = _log_with_feedback(today, "Study", 1.0, "Smart strip study", event_kind="finish")
                if ok_st:
                    st.rerun()

    st.subheader("⚡ Quick Log (Your Most Used First)")
    default_quick = [
        ("Work", 1.0, "+1h Work"),
        ("Study", 1.0, "+1h Study"),
        ("Exercise", 0.75, "+45m Exercise"),
        ("Sleep", 7.0, "+7h Sleep"),
    ]
    if not df.empty:
        top_cats = (
            df.groupby("activity_type")["duration_hours"]
            .count()
            .sort_values(ascending=False)
            .index.tolist()
        )
        preset_map = {
            "Work": (1.0, "+1h Work"),
            "Study": (1.0, "+1h Study"),
            "Exercise": (0.75, "+45m Exercise"),
            "Sleep": (7.0, "+7h Sleep"),
            "Personal Care": (1.0, "+1h Personal Care"),
            "Leisure": (1.0, "+1h Leisure"),
            "Meals": (0.5, "+30m Meals"),
            "Commute": (0.5, "+30m Commute"),
            "Family & Friends": (1.0, "+1h Family"),
            "Other": (1.0, "+1h Other"),
        }
        ordered_quick = []
        for c in top_cats:
            if c in preset_map and len(ordered_quick) < 4:
                hrs_v, lbl_v = preset_map[c]
                ordered_quick.append((c, hrs_v, lbl_v))
        for c, hrs_v, lbl_v in default_quick:
            if len(ordered_quick) < 4 and all(x[0] != c for x in ordered_quick):
                ordered_quick.append((c, hrs_v, lbl_v))
    else:
        ordered_quick = default_quick

    tap_cols = st.columns(4)
    for t_col, (act_t, hrs_v, btn_lbl) in zip(tap_cols, ordered_quick):
        with t_col:
            if st.button(btn_lbl, key=f"quick_most_used_{act_t}", use_container_width=True):
                ok_t, _ = _log_with_feedback(today, act_t, hrs_v, f"Quick 1-tap {act_t}", event_kind="finish")
                if ok_t:
                    st.rerun()

    st.progress(
        min(today_hours / 24.0, 1.0),
        text=f"Today: {today_hours:.2f}h logged · {remaining_hours:.2f}h unlogged in 24h",
    )

    st.divider()
    habit_col1, habit_col2 = st.columns(2)

    with habit_col1:
        st.markdown("**🔄 Yesterday Catch-Up (Protect Your Streak)**")
        st.caption(f"Yesterday ({yesterday}): **{yesterday_hours:.2f}h** logged.")
        y_col1, y_col2, y_col3 = st.columns(3)
        with y_col1:
            y_act = st.selectbox("Activity", ACTIVITIES, key="yest_quick_act")
        with y_col2:
            y_hrs = st.number_input("Hours", min_value=0.25, max_value=24.0, value=1.0, step=0.25, key="yest_quick_hrs")
        with y_col3:
            st.write("")
            if st.button("➕ Log Yesterday", key="log_yest_btn", use_container_width=True):
                ok_y, _ = _log_with_feedback(yesterday, y_act, float(y_hrs), "Yesterday catch-up", event_kind="finish")
                if ok_y:
                    st.rerun()

    with habit_col2:
        st.markdown("**🌙 30-Second Daily Wrap-Up**")
        existing_checkin = load_daily_checkin(today)
        mood_options = ["Energized", "Steady", "Drained / Heavy"]
        default_mood = (
            existing_checkin["mood"]
            if existing_checkin and existing_checkin.get("mood") in mood_options
            else "Steady"
        )
        default_note = existing_checkin.get("note", "") if existing_checkin else ""

        chosen_mood = st.radio(
            "How does today feel?",
            mood_options,
            index=mood_options.index(default_mood),
            horizontal=True,
            key="daily_checkin_mood",
        )
        wrap_c1, wrap_c2 = st.columns([2, 1])
        with wrap_c1:
            checkin_note = st.text_input("Quick wrap-up note", value=default_note, key="daily_checkin_note")
        with wrap_c2:
            st.write("")
            if st.button("✅ Wrap Up Day", use_container_width=True, key="save_checkin_btn"):
                save_daily_checkin(today, chosen_mood, checkin_note)
                st.session_state["action_banner"] = (
                    "success",
                    f"Day wrapped up (**{chosen_mood}**)! 💬 {_pick_motivational_message('finish')}",
                )
                st.rerun()

        if existing_checkin:
            st.caption(
                f"Saved today: **{existing_checkin['mood']}** — "
                f"{existing_checkin.get('note') or 'No note'}"
            )

    st.divider()

    if df.empty:
        st.info("No activities found in this date range. Use Quick Log above, sidebar, or Demo Data Helper.")
    else:
        category_totals = (
            df.groupby("activity_type", as_index=False)["duration_hours"]
            .sum()
            .sort_values("duration_hours", ascending=False)
        )

        chart_col1, chart_col2 = st.columns(2)
        with chart_col1:
            st.subheader("Time by activity")
            pie_chart = px.pie(category_totals, names="activity_type", values="duration_hours", hole=0.48)
            pie_chart.update_traces(
                textposition="inside",
                textinfo="percent",
                hovertemplate="<b>%{label}</b><br>Hours: %{value:.2f}<br>Share: %{percent}<extra></extra>",
            )
            pie_chart.update_layout(template="plotly_dark", margin=dict(l=10, r=10, t=20, b=10), legend_title_text="Activity")
            st.plotly_chart(pie_chart, use_container_width=True)

        with chart_col2:
            st.subheader("Daily hours by activity")
            daily = df.groupby(["activity_date", "activity_type"], as_index=False)["duration_hours"].sum()
            daily["activity_date"] = daily["activity_date"].astype(str)
            bar_chart = px.bar(
                daily,
                x="activity_date",
                y="duration_hours",
                color="activity_type",
                barmode="stack",
                labels={"activity_date": "Date", "duration_hours": "Hours", "activity_type": "Activity"},
            )
            bar_chart.update_traces(hovertemplate="<b>%{fullData.name}</b><br>Hours: %{y:.2f}<extra></extra>")
            bar_chart.update_layout(
                template="plotly_dark",
                height=350,
                margin=dict(l=20, r=20, t=30, b=20),
                legend_title_text="Activity",
                xaxis=dict(title="Date", type="category", tickangle=-30),
                yaxis=dict(title="Hours", rangemode="tozero"),
            )
            st.plotly_chart(bar_chart, use_container_width=True, config={"displayModeBar": False})

    st.divider()
    st.subheader("⏳ Live Focus Countdown Timer")
    st.session_state.setdefault("pomo_running", False)
    st.session_state.setdefault("pomo_end_ts", None)
    st.session_state.setdefault("pomo_cfg", None)

    p_col1, p_col2, p_col3 = st.columns([2, 2, 1])
    with p_col1:
        pomo_mode = st.selectbox(
            "Timer duration",
            [
                ("25 min Pomodoro (0.50h logged)", 25 * 60, "Work", 0.50),
                ("50 min Deep Work (0.75h logged)", 50 * 60, "Work", 0.75),
                ("45 min Study Sprint (0.75h logged)", 45 * 60, "Study", 0.75),
                ("15 sec Demo Test (0.25h logged)", 15, "Study", 0.25),
            ],
            format_func=lambda item: item[0],
            key="pomo_mode_select",
        )
    with p_col2:
        pomo_topic = st.text_input("Focus topic", placeholder="e.g. SQL window functions, PPT demo", key="pomo_topic_input")
    with p_col3:
        st.write("")
        if not st.session_state["pomo_running"]:
            if st.button("▶️ Start Timer", use_container_width=True):
                topic_clean = pomo_topic.strip() or pomo_mode[0]
                st.session_state["pomo_running"] = True
                st.session_state["pomo_end_ts"] = time.time() + pomo_mode[1]
                st.session_state["pomo_cfg"] = {
                    "label": pomo_mode[0],
                    "category": pomo_mode[2],
                    "log_hours": pomo_mode[3],
                    "topic": topic_clean,
                }
                start_quote = _pick_motivational_message("start")
                _send_telegram_alert(
                    f"🚀 *Focus Timer Started!*\n"
                    f"🎯 *Topic:* {topic_clean}\n"
                    f"⏱️ *Planned Duration:* {pomo_mode[3]:.2f}h ({pomo_mode[2]})\n"
                    f"✨ _{start_quote}_"
                )
                st.session_state["action_banner"] = (
                    "success",
                    f"🚀 Started **{topic_clean}** ({pomo_mode[3]:.2f}h {pomo_mode[2]}) · 💬 {start_quote}",
                )
                st.rerun()
        else:
            if st.button("⏹️ Reset Timer", use_container_width=True):
                st.session_state["pomo_running"] = False
                st.session_state["pomo_end_ts"] = None
                st.session_state["pomo_cfg"] = None
                st.rerun()

    if st.session_state["pomo_running"] and st.session_state["pomo_end_ts"]:
        rem_sec = int(round(st.session_state["pomo_end_ts"] - time.time()))
        cfg = st.session_state["pomo_cfg"] or {}
        if rem_sec > 0:
            mins, secs = divmod(rem_sec, 60)
            st.info(f"⏳ **{cfg.get('topic', 'Focus')}** — Time remaining: **`{mins:02d}:{secs:02d}`**")
            time.sleep(1)
            st.rerun()
        else:
            st.session_state["pomo_running"] = False
            st.session_state["pomo_end_ts"] = None
            st.session_state["pomo_cfg"] = None
            saved, msg = _log_with_feedback(
                today,
                cfg.get("category", "Work"),
                float(cfg.get("log_hours", 0.5)),
                f"Pomodoro completed: {cfg.get('topic', 'Focus session')}",
                event_kind="finish",
            )
            if saved:
                st.rerun()
            else:
                st.warning(f"Timer finished, but could not auto-log: {msg}")


# =========================================================
# 8. BALANCE PANEL
# =========================================================

if st.session_state["panel"] == "balance":
    st.header("🧠 Balance Score & Smart Suggestions")

    now_ist = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    today_ist = now_ist.date()

    try:
        week_df = load_activities(today_ist - timedelta(days=6), today_ist)
        prev_week_df = load_activities(today_ist - timedelta(days=13), today_ist - timedelta(days=7))
        todays_plans = load_planned_activities(today_ist, today_ist)
        logged_today = get_daily_total(today_ist)
        goals = merge_goals(load_goal_hours())
        latest_checkin = load_daily_checkin(today_ist)
    except (sqlite3.Error, pd.errors.DatabaseError) as error:
        st.error(f"Could not load data for suggestions: {error}")
        week_df, prev_week_df, todays_plans, logged_today = (
            pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), 0.0
        )
        goals, latest_checkin = merge_goals({}), None

    weekly = weekly_balance(week_df, today_ist, goals)
    prev_weekly = weekly_balance(prev_week_df, today_ist - timedelta(days=7), goals)
    plan_windows = planned_windows_today(todays_plans, now_ist)
    pending_hours = pending_planned_hours(plan_windows, now_ist)
    free_hours = remaining_today(logged_today, pending_hours)

    score_col, logged_col, planned_col, free_col = st.columns(4)
    score_col.metric("⚖️ Weekly balance score", "—" if weekly["score"] is None else f"{weekly['score']} / 100")
    score_col.caption(weekly["label"])
    logged_col.metric("✅ Logged today", f"{logged_today:.2f} h")
    planned_col.metric("📅 Planned (still ahead)", f"{pending_hours:.2f} h")
    free_col.metric("🆓 Unplanned today", f"{free_hours:.2f} h")

    cur_total = float(week_df["duration_hours"].sum()) if not week_df.empty else 0.0
    prev_total = float(prev_week_df["duration_hours"].sum()) if not prev_week_df.empty else 0.0
    cur_work = float(week_df.loc[week_df["activity_type"] == "Work", "duration_hours"].sum()) if not week_df.empty else 0.0
    prev_work = float(prev_week_df.loc[prev_week_df["activity_type"] == "Work", "duration_hours"].sum()) if not prev_week_df.empty else 0.0
    cur_sleep = float(week_df.loc[week_df["activity_type"] == "Sleep", "duration_hours"].sum()) if not week_df.empty else 0.0
    prev_sleep = float(prev_week_df.loc[prev_week_df["activity_type"] == "Sleep", "duration_hours"].sum()) if not prev_week_df.empty else 0.0

    bal_tab1, bal_tab2, bal_tab3 = st.tabs([
        "🩺 Health, WoW & Burnout",
        "🎯 Goals & Pace",
        "💡 Smart Plan",
    ])

    with bal_tab1:
        st.subheader("📊 Week-over-Week (WoW) Comparison")
        w1, w2, w3, w4 = st.columns(4)
        if weekly["score"] is not None and prev_weekly["score"] is not None:
            w1.metric("Balance Score", f"{weekly['score']}", delta=f"{weekly['score'] - prev_weekly['score']:+d} pts")
        else:
            w1.metric("Balance Score", "—" if weekly["score"] is None else f"{weekly['score']}", delta="No prior week")

        w2.metric("Total Logged", f"{cur_total:.1f} h", delta=f"{cur_total - prev_total:+.1f} h")
        w3.metric("Work Hours", f"{cur_work:.1f} h", delta=f"{cur_work - prev_work:+.1f} h", delta_color="inverse")
        w4.metric("Sleep Hours", f"{cur_sleep:.1f} h", delta=f"{cur_sleep - prev_sleep:+.1f} h")

        st.divider()
        st.subheader("🩺 Burnout Risk & Recovery Index")
        burnout_info = compute_burnout_and_recovery(week_df, latest_checkin)
        b_col1, b_col2 = st.columns([1, 3])
        with b_col1:
            rec_val = "—" if burnout_info["recovery_score"] is None else f"{burnout_info['recovery_score']} / 100"
            st.metric("Recovery Index", rec_val)
            st.caption(f"Status: **{burnout_info['risk_level']}**")
        with b_col2:
            st.info(burnout_info["summary"])
            for act in burnout_info["actions"]:
                st.markdown(f"- {act}")

        st.info(f"💬 **Daily Motivation:** {_pick_motivational_message('general')}")

    with bal_tab2:
        st.subheader("🎯 Weekly Goals Progress")
        if weekly["rows"]:
            for row in weekly["rows"]:
                cat = row["category"]
                actual = float(row["actual"])
                target = float(row["target"])
                ratio = min(actual / target, 1.0) if target > 0 else 0.0
                col_p1, col_p2 = st.columns([2, 3])
                with col_p1:
                    st.markdown(f"**{cat}**: {actual:.1f}h / {target:.1f}h target")
                with col_p2:
                    st.progress(ratio, text=f"{actual:.1f} of {target:.1f} hours ({ratio * 100:.0f}%)")

            st.subheader("⏳ Goal Pace & Remaining Effort")
            pace_rows = compute_goal_pace(weekly["rows"], weekly.get("active_days", 0))
            for p_item in pace_rows:
                st.markdown(f"- **{p_item['category']}:** {p_item['status']}")

            chart_rows = []
            for row in weekly["rows"]:
                chart_rows.append({"Category": row["category"], "Hours": row["actual"], "Type": "Logged"})
                chart_rows.append({"Category": row["category"], "Hours": row["target"], "Type": "Target / limit"})
            balance_fig = px.bar(
                pd.DataFrame(chart_rows),
                x="Category",
                y="Hours",
                color="Type",
                barmode="group",
                title=f"Logged vs target ({weekly['active_days']} active day(s) in the last 7)",
            )
            st.plotly_chart(balance_fig, use_container_width=True)

        def _reset_goals_callback():
            try:
                reset_goal_hours()
                for goal_category, (_, default_hours) in WEEKLY_TARGETS.items():
                    st.session_state[f"goal_{goal_category}"] = float(default_hours)
                st.session_state["goals_message"] = ("success", "Goals reset to the defaults.")
            except sqlite3.Error as error:
                st.session_state["goals_message"] = ("error", f"Could not reset goals: {error}")

        with st.expander("⚙️ My weekly goals", expanded=False):
            for goal_category in goals:
                st.session_state.setdefault(f"goal_{goal_category}", float(goals[goal_category][1]))

            with st.form("goals_form"):
                goal_cols = st.columns(2)
                new_goals = {}
                for position, (goal_category, (goal_kind, _)) in enumerate(WEEKLY_TARGETS.items()):
                    limit_word = "at most" if goal_kind == "max" else "at least"
                    new_goals[goal_category] = goal_cols[position % 2].number_input(
                        f"{goal_category} ({limit_word}, h/week)",
                        min_value=0.0,
                        max_value=168.0,
                        step=0.5,
                        key=f"goal_{goal_category}",
                    )
                goals_submitted = st.form_submit_button("💾 Save goals")

            st.button("↩️ Reset to defaults", on_click=_reset_goals_callback)
            goals_message = st.session_state.pop("goals_message", None)
            if goals_message:
                (st.success if goals_message[0] == "success" else st.error)(goals_message[1])

            if goals_submitted:
                goal_errors = validate_goals(new_goals)
                if goal_errors:
                    for goal_error in goal_errors:
                        st.error(goal_error)
                else:
                    try:
                        save_goal_hours(new_goals)
                        st.session_state["goals_message"] = ("success", "Goals saved.")
                        st.rerun()
                    except sqlite3.Error as error:
                        st.error(f"Could not save goals: {error}")

    with bal_tab3:
        st.subheader("💡 Suggested plan for the rest of today")
        suggestions, suggestion_tips = suggest_activities(now_ist, plan_windows, weekly, free_hours)
        for tip in suggestion_tips:
            st.info(tip)

        if suggestions and st.button("⚡ Auto-Schedule All Suggested Slots", key="auto_fill_all_suggestions", type="primary"):
            added_cnt = 0
            for item in suggestions:
                ok_a, _ = save_planned_activity(
                    today_ist,
                    item["category"],
                    f"{item['start']:%H:%M}",
                    f"{item['end']:%H:%M}",
                    "Auto-scheduled by smart balance plan",
                )
                if ok_a:
                    added_cnt += 1
            st.session_state["action_banner"] = (
                "success",
                f"Auto-scheduled {added_cnt} suggested slot(s) into Planner · 💬 {_pick_motivational_message('start')}",
            )
            st.rerun()

        for index, item in enumerate(suggestions):
            text_col, button_col = st.columns([4, 1])
            with text_col:
                st.markdown(f"**🕒 {item['start']:%H:%M} – {item['end']:%H:%M} · {item['category']}** ({item['hours']:.2f} h)")
                st.caption(item["reason"])
            with button_col:
                if st.button(
                    "➕ Add to plan",
                    key=f"add_suggestion_{index}_{item['category']}_{item['start']:%H%M}",
                    use_container_width=True,
                ):
                    try:
                        saved, message = save_planned_activity(
                            today_ist,
                            item["category"],
                            f"{item['start']:%H:%M}",
                            f"{item['end']:%H:%M}",
                            "Suggested by balance assistant",
                        )
                        if saved:
                            st.session_state["action_banner"] = (
                                "success",
                                f"Suggested activity added to plan! · 💬 {_pick_motivational_message('start')}",
                            )
                            st.rerun()
                        else:
                            st.error(message)
                    except sqlite3.Error as error:
                        st.error(f"Could not save planned activity: {error}")


# =========================================================
# 8B. DEDICATED AI COACH CHAT PANEL
# =========================================================

if st.session_state["panel"] == "coach":
    st.header("🤖 Dedicated AI Balance Coach Chat")
    st.caption("Ask questions about your work-life balance, sleep, burnout risk, or how to plan your day.")

    now_ist = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    today_ist = now_ist.date()
    week_df_c = load_activities(today_ist - timedelta(days=6), today_ist)
    goals_c = merge_goals(load_goal_hours())
    weekly_c = weekly_balance(week_df_c, today_ist, goals_c)
    checkin_c = load_daily_checkin(today_ist)
    burnout_c = compute_burnout_and_recovery(week_df_c, checkin_c)

    cur_tot_c = float(week_df_c["duration_hours"].sum()) if not week_df_c.empty else 0.0
    cur_wrk_c = float(week_df_c.loc[week_df_c["activity_type"] == "Work", "duration_hours"].sum()) if not week_df_c.empty else 0.0
    cur_slp_c = float(week_df_c.loc[week_df_c["activity_type"] == "Sleep", "duration_hours"].sum()) if not week_df_c.empty else 0.0
    score_c = weekly_c["score"] if weekly_c["score"] is not None else 50

    st.session_state.setdefault("coach_chat_history", [])

    if not st.session_state["coach_chat_history"]:
        from ai_coach import get_ai_weekly_coach_insights

        initial_brief = get_ai_weekly_coach_insights(
            week_df_c, cur_tot_c, cur_wrk_c, cur_slp_c, score_c, latest_checkin=checkin_c
        )
        st.session_state["coach_chat_history"].append({
            "role": "assistant",
            "content": (
                f"{initial_brief}\n\n"
                f"**Recovery Index:** {burnout_c['recovery_score'] or '—'}/100 ({burnout_c['risk_level']})\n"
                f"💬 *Motivation:* {_pick_motivational_message('general')}"
            ),
        })

    q_col1, q_col2, q_col3 = st.columns(3)
    quick_prompts = [
        ("📉 How can I reduce burnout?", "How can I reduce my burnout risk and improve recovery this week?"),
        ("🎯 How to hit my goals?", "What should I focus on today to stay on pace with my weekly goals?"),
        ("✨ Give me a boost", "Give me a quick practical routine tip and motivational boost for today."),
    ]
    triggered_prompt = None
    for q_col, (q_lbl, q_txt) in zip([q_col1, q_col2, q_col3], quick_prompts):
        with q_col:
            if st.button(q_lbl, key=f"coach_qp_{q_lbl}", use_container_width=True):
                triggered_prompt = q_txt

    for msg_item in st.session_state["coach_chat_history"]:
        with st.chat_message(msg_item["role"]):
            st.markdown(msg_item["content"])

    user_chat_input = st.chat_input("Ask your AI Balance Coach anything...")
    prompt_to_run = user_chat_input or triggered_prompt

    if prompt_to_run:
        st.session_state["coach_chat_history"].append({"role": "user", "content": prompt_to_run})
        with st.chat_message("user"):
            st.markdown(prompt_to_run)

        lower_q = prompt_to_run.lower()
        exer_c = float(week_df_c.loc[week_df_c["activity_type"] == "Exercise", "duration_hours"].sum()) if not week_df_c.empty else 0.0
        study_c = float(week_df_c.loc[week_df_c["activity_type"] == "Study", "duration_hours"].sum()) if not week_df_c.empty else 0.0
        rem_today_c = max(0.0, 24.0 - get_daily_total(today_ist))

        if any(k in lower_q for k in ["burnout", "stress", "tired", "drained", "heavy", "rest"]):
            reply_body = (
                f"### 🩺 Burnout & Recovery Analysis\n"
                f"- **Current Risk:** {burnout_c['risk_level']} (Recovery Index: **{burnout_c['recovery_score'] or '—'}/100**)\n"
                f"- **Diagnosis:** {burnout_c['summary']}\n"
                + "\n".join([f"- **Action:** {a}" for a in burnout_c["actions"]])
            )
        elif any(k in lower_q for k in ["sleep", "insomnia", "wake", "night"]):
            avg_slp = cur_slp_c / max(weekly_c.get("active_days", 1), 1)
            reply_body = (
                f"### 💤 Sleep & Recharge Check\n"
                f"- You logged **{cur_slp_c:.1f}h** of sleep over the last 7 days (~**{avg_slp:.1f}h/active day**).\n"
                f"- Target benchmark is **7.0–8.0h/night**. Try logging a `1.0h Personal Care` wind-down block 45 minutes before bed."
            )
        elif any(k in lower_q for k in ["work", "overwork", "office", "focus", "productive"]):
            avg_wrk = cur_wrk_c / max(weekly_c.get("active_days", 1), 1)
            reply_body = (
                f"### 💼 Workload & Deep Focus Breakdown\n"
                f"- Total Work this week: **{cur_wrk_c:.1f}h** (~**{avg_wrk:.1f}h/active day**).\n"
                f"- Use a **50-min Deep Work** Pomodoro block followed by a 10-minute screen-free break to keep output high without fatigue."
            )
        elif any(k in lower_q for k in ["exercise", "workout", "health", "fitness", "walk"]):
            reply_body = (
                f"### 🏃 Movement & Fitness Check\n"
                f"- You logged **{exer_c:.1f}h** of Exercise in the last 7 days.\n"
                f"- Even a **45-minute** walk or stretch today boosts your Balance Score and lowers burnout strain."
            )
        elif any(k in lower_q for k in ["study", "learn", "skill", "sql", "python"]):
            reply_body = (
                f"### 📚 Study & Upskilling Pace\n"
                f"- Study logged this week: **{study_c:.1f}h**.\n"
                f"- You still have **{rem_today_c:.1f}h** unlogged today—try scheduling a 45-min Study Sprint in Planner."
            )
        elif any(k in lower_q for k in ["goal", "pace", "target", "score"]):
            pace_list = compute_goal_pace(weekly_c.get("rows", []), weekly_c.get("active_days", 0))
            pace_txt = "\n".join([f"- **{p['category']}:** {p['status']}" for p in pace_list]) or "- Log a few activities to calculate goal pace."
            reply_body = f"### 🎯 Your 7-Day Goal Pace (Score: {score_c}/100)\n{pace_txt}"
        elif any(k in lower_q for k in ["next", "plan", "today", "schedule", "free", "remaining"]):
            todays_p = load_planned_activities(today_ist, today_ist)
            pending_p = todays_p[todays_p["status"] == "Planned"] if not todays_p.empty else pd.DataFrame()
            next_plan_str = (
                f"**{pending_p.iloc[0]['activity_type']}** at **{pending_p.iloc[0]['start_time']}–{pending_p.iloc[0]['end_time']}**"
                if not pending_p.empty else "No pending blocks scheduled yet"
            )
            reply_body = (
                f"### 🗓️ Today's Remaining Window\n"
                f"- **Unlogged hours left in 24h:** {rem_today_c:.2f}h\n"
                f"- **Next scheduled task:** {next_plan_str}\n"
                f"- Tip: Add a quick block in **Planner** to receive a **5-minute heads-up alert** on Telegram."
            )
        else:
            from ai_coach import get_ai_weekly_coach_insights
            base_insight = get_ai_weekly_coach_insights(
                week_df_c, cur_tot_c, cur_wrk_c, cur_slp_c, score_c, latest_checkin=checkin_c
            )
            reply_body = (
                f"### 📊 Custom Insight for: *\"{prompt_to_run}\"*\n"
                f"{base_insight}\n"
                f"- **Snapshot:** Total **{cur_tot_c:.1f}h** · Work **{cur_wrk_c:.1f}h** · Sleep **{cur_slp_c:.1f}h** · Exercise **{exer_c:.1f}h** · Study **{study_c:.1f}h**"
            )

        full_reply = f"{reply_body}\n\n💬 *Motivation:* {_pick_motivational_message('general')}"
        st.session_state["coach_chat_history"].append({"role": "assistant", "content": full_reply})
        with st.chat_message("assistant"):
            st.markdown(full_reply)


# =========================================================
# 9. PLANNER PANEL
# =========================================================

if st.session_state["panel"] == "planner":
    st.header("🗓️ Activity Planner")
    planner_tab_add, planner_tab_manage = st.tabs(["➕ Add a plan", "📋 Manage plans"])

    with planner_tab_add:
        with st.form("add_planned_activity_form", clear_on_submit=True):
            plan_col1, plan_col2 = st.columns(2)
            with plan_col1:
                planned_date = st.date_input("Planned date", value=today, key="planned_activity_date")
                planned_type = st.selectbox("Activity type", ACTIVITIES, key="planned_activity_type")
                planned_start = st.time_input("Start time", value=datetime.strptime("09:00", "%H:%M").time(), key="planned_start_time")
            with plan_col2:
                planned_end = st.time_input("End time", value=datetime.strptime("10:00", "%H:%M").time(), key="planned_end_time")
                planned_notes = st.text_input("Notes (optional)", max_chars=200, key="planned_activity_notes")

            save_plan_clicked = st.form_submit_button("💾 Save planned activity", use_container_width=True)

        if save_plan_clicked:
            try:
                saved, message = save_planned_activity(
                    planned_date,
                    planned_type,
                    planned_start.strftime("%H:%M"),
                    planned_end.strftime("%H:%M"),
                    planned_notes,
                )
                if saved:
                    st.session_state["action_banner"] = (
                        "success",
                        f"{message} · 💬 {_pick_motivational_message('start')}",
                    )
                    st.rerun()
                else:
                    st.error(message)
            except sqlite3.Error as error:
                st.error(f"Could not save planned activity: {error}")

    with planner_tab_manage:
        range_col1, range_col2, trig_col3 = st.columns([2, 2, 2])
        with range_col1:
            planner_from = st.date_input("Show plans from", value=today - timedelta(days=7), key="planner_filter_from")
        with range_col2:
            planner_to = st.date_input("Show plans to", value=today + timedelta(days=30), key="planner_filter_to")
        with trig_col3:
            st.write("")
            if st.button("📨 Send Due Reminders Now", key="send_due_reminders_btn", use_container_width=True, type="primary"):
                total_due, sent_n, fail_n = _process_due_reminders_now()
                if total_due == 0:
                    st.session_state["action_banner"] = (
                        "warning",
                        "No pending reminders are within their 5-minute trigger window right now. Add a plan starting within 5 minutes (or past start time) and click again.",
                    )
                else:
                    st.session_state["action_banner"] = (
                        "success" if sent_n > 0 else "warning",
                        f"Reminders processed ({total_due} due): **{sent_n} Sent**, **{fail_n} Failed**.",
                    )
                st.rerun()

        if planner_from > planner_to:
            st.error("The start date cannot be later than the end date.")
        else:
            try:
                mark_overdue_activities_failed()
                planned_df = load_planned_activities(planner_from, planner_to)
            except sqlite3.Error as error:
                st.error(f"Could not load planned activities: {error}")
                planned_df = pd.DataFrame()

            if planned_df.empty:
                st.session_state.pop("managed_plan_id", None)
                st.info("No planned activities found in this date range. Add a plan in the first tab.")
            else:
                india_tz = ZoneInfo("Asia/Kolkata")
                now_local = datetime.now(india_tz)

                def _plan_datetime(row, time_column):
                    plan_date = row["activity_date"]
                    if isinstance(plan_date, str):
                        plan_date = date.fromisoformat(plan_date)
                    plan_time = datetime.strptime(str(row[time_column]), "%H:%M").time()
                    return datetime.combine(plan_date, plan_time).replace(tzinfo=india_tz)

                plan_rows = planned_df.copy()
                plan_rows["_start_dt"] = plan_rows.apply(lambda row: _plan_datetime(row, "start_time"), axis=1)
                plan_rows["_end_dt"] = plan_rows.apply(lambda row: _plan_datetime(row, "end_time"), axis=1)
                is_planned = plan_rows["status"].eq("Planned")

                active_df = plan_rows[is_planned & (plan_rows["_start_dt"] <= now_local) & (plan_rows["_end_dt"] > now_local)].copy()
                upcoming_df = plan_rows[is_planned & (plan_rows["_start_dt"] > now_local)].copy()
                completed_df = plan_rows[plan_rows["status"].eq("Completed")].copy()
                activity_failed_df = plan_rows[plan_rows["status"].eq("Failed")].copy()

                try:
                    reminder_df = load_reminder_history(planner_from, planner_to)
                except sqlite3.Error as error:
                    st.error(f"Could not load reminder history: {error}")
                    reminder_df = pd.DataFrame()

                if reminder_df.empty:
                    pending_rem_df = pd.DataFrame()
                    failed_df = pd.DataFrame()
                    sent_df = pd.DataFrame()
                else:
                    norm_status = reminder_df["reminder_status"].fillna("pending").astype(str).str.strip().str.lower()
                    pending_rem_df = reminder_df[norm_status.eq("pending")].copy()
                    failed_df = reminder_df[norm_status.eq("failed")].copy()
                    sent_df = reminder_df[norm_status.eq("sent")].copy()

                def _show_plan_table(frame):
                    if frame.empty:
                        st.info("Nothing to show in this section right now.")
                        return
                    view = frame.drop(columns=[c for c in ["_start_dt", "_end_dt"] if c in frame.columns]).copy()
                    view["activity_date"] = view["activity_date"].astype(str)
                    columns = ["id", "activity_date", "start_time", "end_time", "activity_type", "status", "notes"]
                    if "activity_failure_reason" in view.columns:
                        view["activity_failure_reason"] = view["activity_failure_reason"].fillna("").astype(str)
                        view = view.rename(columns={"activity_failure_reason": "why_failed"})
                        columns.append("why_failed")
                    st.dataframe(view[columns], use_container_width=True, hide_index=True)

                def _show_reminder_table(frame):
                    if frame.empty:
                        st.info("No notification records in this section.")
                        return
                    columns = [
                        "reminder_id", "activity_id", "activity_date", "start_time",
                        "activity_type", "channel", "reminder_at", "reminder_status",
                    ]
                    if "failure_reason" in frame.columns:
                        columns.append("failure_reason")
                    st.dataframe(frame[columns], use_container_width=True, hide_index=True)

                st.subheader("📌 Activity & Notification Status")
                status_tabs = st.tabs([
                    f"🟢 Active ({len(active_df)})",
                    f"📅 Upcoming ({len(upcoming_df)})",
                    f"❌ Activity Failed ({len(activity_failed_df)})",
                    f"⏳ Pending ({len(pending_rem_df)})",
                    f"📨 Notification Failed ({len(failed_df)})",
                    f"📨 Sent ({len(sent_df)})",
                    f"✅ Completed ({len(completed_df)})",
                ])
                with status_tabs[0]:
                    _show_plan_table(active_df)
                with status_tabs[1]:
                    _show_plan_table(upcoming_df)
                with status_tabs[2]:
                    _show_plan_table(activity_failed_df)
                with status_tabs[3]:
                    _show_reminder_table(pending_rem_df)
                with status_tabs[4]:
                    _show_reminder_table(failed_df)
                with status_tabs[5]:
                    _show_reminder_table(sent_df)
                with status_tabs[6]:
                    _show_plan_table(completed_df)

                st.divider()
                st.subheader("All planned activities")
                display_plans = planned_df.copy()
                display_plans["activity_date"] = display_plans["activity_date"].astype(str)
                display_plans["activity_failure_reason"] = display_plans["activity_failure_reason"].fillna("").astype(str)
                st.dataframe(
                    display_plans[[
                        "id", "activity_date", "start_time", "end_time",
                        "activity_type", "status", "notes", "activity_failure_reason",
                    ]],
                    use_container_width=True,
                    hide_index=True,
                )

                plan_ids = planned_df["id"].astype(int).tolist()
                st.session_state.setdefault("managed_plan_id", plan_ids[0])
                if st.session_state["managed_plan_id"] not in plan_ids:
                    st.session_state["managed_plan_id"] = plan_ids[0]

                selected_plan_id = st.selectbox(
                    "Select a planned activity to manage",
                    plan_ids,
                    index=plan_ids.index(st.session_state["managed_plan_id"]),
                    format_func=lambda plan_id: (
                        f"#{plan_id} | "
                        f"{planned_df.loc[planned_df['id'] == plan_id, 'activity_date'].iloc[0]} | "
                        f"{planned_df.loc[planned_df['id'] == plan_id, 'start_time'].iloc[0]}–"
                        f"{planned_df.loc[planned_df['id'] == plan_id, 'end_time'].iloc[0]} | "
                        f"{planned_df.loc[planned_df['id'] == plan_id, 'activity_type'].iloc[0]} "
                        f"({planned_df.loc[planned_df['id'] == plan_id, 'status'].iloc[0]})"
                    ),
                    key="selected_planned_activity_id",
                )
                st.session_state["managed_plan_id"] = selected_plan_id
                selected_plan = planned_df.loc[planned_df["id"] == selected_plan_id].iloc[0]

                selected_start = datetime.strptime(str(selected_plan["start_time"]), "%H:%M").time()
                selected_end = datetime.strptime(str(selected_plan["end_time"]), "%H:%M").time()

                qa1, qa2 = st.columns(2)
                with qa1:
                    if st.button("✅ Quick Mark Completed", key="quick_complete_plan_btn", use_container_width=True):
                        changed, msg = update_planned_activity_status(selected_plan_id, "Completed")
                        if changed:
                            st.session_state["action_banner"] = (
                                "success",
                                f"Plan #{selected_plan_id} completed & auto-logged · Today: **{get_daily_total(today):.2f} / 24h** · "
                                f"💬 {_pick_motivational_message('finish')}",
                            )
                            st.rerun()
                        else:
                            st.error(msg)
                with qa2:
                    if st.button("❌ Quick Mark Missed", key="quick_fail_plan_btn", use_container_width=True):
                        changed, msg = update_planned_activity_status(
                            selected_plan_id, "Failed", "Marked Missed via quick action."
                        )
                        if changed:
                            st.session_state["action_banner"] = ("warning", f"Plan #{selected_plan_id} marked Missed.")
                            st.rerun()
                        else:
                            st.error(msg)

                st.subheader("✏️ Edit planned activity")
                with st.form("edit_planned_activity_form"):
                    edit_plan_col1, edit_plan_col2 = st.columns(2)
                    with edit_plan_col1:
                        edit_plan_date = st.date_input(
                            "Edit date",
                            value=date.fromisoformat(str(selected_plan["activity_date"])),
                            key="edit_planned_date",
                        )
                        edit_plan_type = st.selectbox(
                            "Edit activity",
                            ACTIVITIES,
                            index=ACTIVITIES.index(selected_plan["activity_type"]) if selected_plan["activity_type"] in ACTIVITIES else 0,
                            key="edit_planned_type",
                        )
                        edit_plan_start = st.time_input("Edit start time", value=selected_start, key="edit_planned_start")
                    with edit_plan_col2:
                        edit_plan_end = st.time_input("Edit end time", value=selected_end, key="edit_planned_end")
                        edit_plan_notes = st.text_input(
                            "Edit notes",
                            value="" if pd.isna(selected_plan["notes"]) else str(selected_plan["notes"]),
                            max_chars=200,
                            key="edit_planned_notes",
                        )

                    update_plan_clicked = st.form_submit_button("Update planned activity")

                if update_plan_clicked:
                    try:
                        updated, message = update_planned_activity(
                            selected_plan_id,
                            edit_plan_date,
                            edit_plan_type,
                            edit_plan_start.strftime("%H:%M"),
                            edit_plan_end.strftime("%H:%M"),
                            edit_plan_notes,
                        )
                        if updated:
                            st.session_state["action_banner"] = ("success", message)
                            st.rerun()
                        else:
                            st.error(message)
                    except sqlite3.Error as error:
                        st.error(f"Could not update planned activity: {error}")

                status_col, delete_col = st.columns(2)
                with status_col:
                    status_options = ["Planned", "Completed", "Failed", "Cancelled"]
                    current_status = str(selected_plan["status"])
                    if current_status not in status_options:
                        current_status = "Planned"
                    new_plan_status = st.selectbox(
                        "Activity status",
                        status_options,
                        index=status_options.index(current_status),
                        key="planned_activity_status",
                    )
                    if st.button("Update status", key="update_planned_status"):
                        try:
                            changed, message = update_planned_activity_status(selected_plan_id, new_plan_status)
                            if changed:
                                st.session_state["action_banner"] = ("success", message)
                                st.rerun()
                            else:
                                st.error(message)
                        except sqlite3.Error as error:
                            st.error(f"Could not update status: {error}")

                with delete_col:
                    confirm_plan_delete = st.checkbox(
                        f"Confirm deletion of planned activity #{selected_plan_id}",
                        key=f"confirm_planned_delete_{selected_plan_id}",
                    )
                    if st.button("🗑️ Delete planned activity", key="delete_planned_activity"):
                        if not confirm_plan_delete:
                            st.warning("Please confirm before deleting this planned activity.")
                        else:
                            try:
                                if delete_planned_activity(selected_plan_id):
                                    st.session_state.pop("managed_plan_id", None)
                                    st.session_state["action_banner"] = ("success", "Planned activity deleted.")
                                    st.rerun()
                                else:
                                    st.error("Planned activity not found.")
                            except sqlite3.Error as error:
                                st.error(f"Could not delete planned activity: {error}")


# =========================================================
# 10. ANALYTICS PANEL
# =========================================================

if st.session_state["panel"] == "analytics":
    st.header("📈 Advanced Analytics")

    if df.empty:
        st.info("Add activities to view advanced analytics.")
    else:
        analytics_col1, analytics_col2 = st.columns(2)

        allocation = (
            df.groupby("activity_type", as_index=False)["duration_hours"]
            .sum()
            .sort_values("duration_hours", ascending=False)
        )
        total_allocation = float(allocation["duration_hours"].sum())
        allocation["percentage"] = allocation["duration_hours"] / total_allocation * 100
        allocation["percentage_label"] = allocation["percentage"].map(lambda value: f"{value:.2f}%")

        with analytics_col1:
            st.subheader("Time Allocation (%)")
            display_allocation = allocation[["activity_type", "duration_hours", "percentage"]].rename(
                columns={"activity_type": "Activity", "duration_hours": "Total Hours", "percentage": "Share (%)"}
            )
            st.dataframe(
                display_allocation.style.format({"Total Hours": "{:.2f}", "Share (%)": "{:.2f}%"}),
                use_container_width=True,
                hide_index=True,
            )

            allocation_chart = px.bar(
                allocation,
                x="activity_type",
                y="percentage",
                text="percentage_label",
                labels={"activity_type": "Activity", "percentage": "Share of Logged Time (%)"},
                title="Activity Distribution",
            )
            allocation_chart.update_traces(
                texttemplate="%{y:.2f}%",
                textposition="outside",
                hovertemplate="<b>%{x}</b><br>Share: %{y:.2f}%<extra></extra>",
            )
            allocation_chart.update_layout(
                template="plotly_dark",
                yaxis_range=[0, 110],
                yaxis_ticksuffix="%",
                margin=dict(l=10, r=10, t=45, b=10),
            )
            st.plotly_chart(allocation_chart, use_container_width=True)

        with analytics_col2:
            st.subheader("Time Trends")
            trend_period = st.selectbox("Group data by", ["Daily", "Weekly", "Monthly"], key="trend_period")
            trend_data = df.copy()
            trend_data["activity_date"] = pd.to_datetime(trend_data["activity_date"])

            if trend_period == "Daily":
                trend_data["period"] = trend_data["activity_date"].dt.strftime("%Y-%m-%d")
            elif trend_period == "Weekly":
                trend_data["period"] = (
                    trend_data["activity_date"].dt.to_period("W-SUN").dt.start_time.dt.strftime("%Y-%m-%d")
                )
            else:
                trend_data["period"] = trend_data["activity_date"].dt.strftime("%Y-%m")

            trend_summary = trend_data.groupby(["period", "activity_type"], as_index=False)["duration_hours"].sum()
            trend_chart = px.bar(
                trend_summary,
                x="period",
                y="duration_hours",
                color="activity_type",
                barmode="stack",
                labels={"period": trend_period, "duration_hours": "Hours", "activity_type": "Activity"},
                title=f"{trend_period} Activity Hours",
            )
            trend_chart.update_layout(
                template="plotly_dark",
                height=380,
                margin=dict(l=20, r=20, t=45, b=30),
                legend_title_text="Activity",
                xaxis=dict(title=trend_period, type="category", tickangle=-30),
                yaxis=dict(title="Hours", rangemode="tozero"),
                hovermode="x unified",
            )
            trend_chart.update_xaxes(type="category")
            st.plotly_chart(trend_chart, use_container_width=True)

        st.subheader("🔎 Data Quality Checks")
        daily_totals = df.groupby("activity_date")["duration_hours"].sum()
        missing_notes = df["notes"].fillna("").astype(str).str.strip().eq("").sum()

        q1, q2, q3 = st.columns(3)
        q1.metric("Dates with records", int(df["activity_date"].nunique()))
        q2.metric("Dates exceeding 24 hours", int((daily_totals > 24).sum()))
        q3.metric("Records with missing notes", int(missing_notes))

        if (daily_totals > 24).any():
            st.warning("Some dates exceed 24 logged hours. Review records for overlaps or errors.")
        else:
            st.success("No daily totals exceed 24 hours in the selected period.")


# =========================================================
# 11. RECORDS PANEL
# =========================================================

if st.session_state["panel"] == "records":
    st.header("🗂️ Activity Records & Export")

    backup_bytes = get_database_backup_bytes()
    if backup_bytes:
        st.download_button(
            "🛡️ Download SQLite Database Backup (.db)",
            data=backup_bytes,
            file_name=f"work_life_balance_backup_{today}.db",
            mime="application/octet-stream",
        )

    if df.empty:
        st.info("No records are available for the selected date range.")
    else:
        display_records = df.copy()
        if "created_at" in display_records.columns:
            display_records["logged_time"] = pd.to_datetime(display_records["created_at"], errors="coerce").dt.strftime("%H:%M")
            cols_order = ["id", "activity_date", "logged_time", "activity_type", "duration_hours", "notes"]
            display_records = display_records[[c for c in cols_order if c in display_records.columns]]
        else:
            display_records = display_records[["id", "activity_date", "activity_type", "duration_hours", "notes"]]

        day_used_rec = get_daily_total(today)
        rem_rec = max(0.0, 24.0 - day_used_rec)
        st.caption(f"🕒 Today ({today}): **{day_used_rec:.2f}h** logged · **{rem_rec:.2f}h** remaining in 24h day.")
        st.dataframe(display_records, use_container_width=True, hide_index=True)

        col_exp1, col_exp2 = st.columns(2)
        with col_exp1:
            st.download_button(
                "⬇️ Download Filtered Report (CSV)",
                data=display_records.to_csv(index=False).encode("utf-8"),
                file_name=f"work_life_balance_report_{start_date}_to_{end_date}.csv",
                mime="text/csv",
                use_container_width=True,
            )
        with col_exp2:
            total_logged_hours = display_records["duration_hours"].sum()
            st.info(f"📊 Total hours in this report: **{total_logged_hours:.2f} hrs** across {len(display_records)} records.")

        st.divider()
        st.subheader("✏️ Edit or delete a record")

        record_ids = df["id"].astype(int).tolist()
        selected_id = st.selectbox("Select record ID", record_ids, key="selected_record_id")
        selected = df.loc[df["id"] == selected_id].iloc[0]
        selected_type = selected["activity_type"]
        edit_activities = ACTIVITIES + [selected_type] if selected_type not in ACTIVITIES else ACTIVITIES

        with st.form("edit_activity_form"):
            edit_date = st.date_input("Edit date", value=date.fromisoformat(str(selected["activity_date"])))
            edit_type = st.selectbox("Edit activity", edit_activities, index=edit_activities.index(selected_type))
            edit_hours = st.number_input("Edit duration (hours)", min_value=0.25, max_value=24.0, value=float(selected["duration_hours"]), step=0.25)
            current_notes = "" if pd.isna(selected["notes"]) else str(selected["notes"])
            edit_notes = st.text_input("Edit notes", value=current_notes, max_chars=200)
            update_clicked = st.form_submit_button("Update record")

        if update_clicked:
            try:
                updated, message = update_activity(selected_id, edit_date, edit_type, float(edit_hours), edit_notes)
                if updated:
                    st.session_state["action_banner"] = ("success", message)
                    st.rerun()
                else:
                    st.error(message)
            except sqlite3.Error as error:
                st.error(f"Could not update record: {error}")

        confirm_delete = st.checkbox(f"I confirm that I want to delete record ID {selected_id}", key="confirm_delete")
        if st.button("🗑️ Delete selected record"):
            if not confirm_delete:
                st.warning("Confirm deletion before continuing.")
            else:
                try:
                    if delete_activity(selected_id):
                        st.session_state["action_banner"] = ("success", "Record deleted successfully.")
                        st.rerun()
                    else:
                        st.error("Record not found.")
                except sqlite3.Error as error:
                    st.error(f"Could not delete record: {error}")


# =========================================================
# 12. FOOTER
# =========================================================

st.divider()
st.caption("Work-Life Balance Manager | Python • Streamlit • SQLite • Plotly")
st.caption(
    "Records are stored locally in SQLite on this computer. Back up the database regularly.\n"
    "\n Application developed by Virbhadra Yalsangi."
)