from datetime import date
import pandas as pd


def compute_burnout_and_recovery(week_df: pd.DataFrame, latest_checkin: dict | None = None) -> dict:
    if week_df is None or week_df.empty:
        return {
            "risk_level": "Unknown",
            "recovery_score": None,
            "summary": "Add activity logs over the last 7 days to compute Burnout Risk & Recovery Index.",
            "actions": ["Log at least 2–3 days of Work, Sleep, and Exercise to unlock risk tracking."],
        }

    df = week_df.copy()
    df["activity_date"] = pd.to_datetime(df["activity_date"]).dt.date
    active_days = max(int(df["activity_date"].nunique()), 1)

    work_hrs = float(df.loc[df["activity_type"] == "Work", "duration_hours"].sum())
    sleep_hrs = float(df.loc[df["activity_type"] == "Sleep", "duration_hours"].sum())
    exercise_hrs = float(df.loc[df["activity_type"] == "Exercise", "duration_hours"].sum())
    personal_hrs = float(df.loc[df["activity_type"] == "Personal Care", "duration_hours"].sum())

    avg_work_day = work_hrs / active_days
    avg_sleep_day = sleep_hrs / active_days
    mood = (latest_checkin or {}).get("mood", "Steady")

    risk_points = 0
    if avg_work_day > 8.5:
        risk_points += 40
    elif avg_work_day > 7.5:
        risk_points += 22

    if sleep_hrs > 0 and avg_sleep_day < 6.5:
        risk_points += 35
    elif sleep_hrs == 0:
        risk_points += 20

    if exercise_hrs < 2.5:
        risk_points += 15
    if personal_hrs < 3.0:
        risk_points += 10
    if mood == "Drained / Heavy":
        risk_points += 15

    risk_points = min(100, risk_points)
    recovery_score = max(0, min(100, 100 - risk_points))

    if risk_points >= 60:
        risk_level = "High Risk"
        summary = "High workload or recovery gap detected. Prioritize rest and cap work hours today."
    elif risk_points >= 30:
        risk_level = "Moderate Risk"
        summary = "Early strain signals visible. Balance work blocks with sleep, movement, and wind-down time."
    else:
        risk_level = "Low Risk"
        summary = "Healthy recovery rhythm. Your work, sleep, and personal care are well aligned."

    actions = []
    if avg_work_day > 7.5:
        actions.append(f"Cap daily work around 6.5–7.0h (current average: {avg_work_day:.1f}h/active day).")
    if avg_sleep_day < 7.0:
        actions.append(f"Aim for 7.0–8.0h sleep per night (current average: {avg_sleep_day:.1f}h/active day).")
    if exercise_hrs < 3.0:
        actions.append(f"Add short 30–45m movement sessions (logged {exercise_hrs:.1f}h in last 7 days).")
    if mood == "Drained / Heavy":
        actions.append("Keep today's schedule light and take a screen-free wind-down break.")
    if not actions:
        actions.append("Maintain your current routine and keep logging daily check-ins.")

    return {
        "risk_level": risk_level,
        "recovery_score": recovery_score,
        "summary": summary,
        "actions": actions,
    }


def compute_goal_pace(weekly_rows: list[dict], active_days: int) -> list[dict]:
    remaining_days = max(1, 7 - int(active_days))
    pace_items = []
    for row in weekly_rows or []:
        kind = row.get("kind", "min")
        actual = float(row.get("actual", 0.0))
        target = float(row.get("target", 0.0))
        if kind == "min":
            gap = max(0.0, target - actual)
            per_day_needed = gap / remaining_days if gap > 0 else 0.0
            status = "Target met" if gap <= 0 else f"Need {gap:.1f}h more (~{per_day_needed:.2f}h/day)"
        else:
            remaining_cap = max(0.0, target - actual)
            status = "Limit exceeded" if actual > target else f"{remaining_cap:.1f}h cap remaining"
        pace_items.append({
            "category": row.get("category", ""),
            "status": status,
        })
    return pace_items